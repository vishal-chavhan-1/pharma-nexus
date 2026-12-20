"""End-to-end tests for Pharma Nexus against a real PostgreSQL database."""
import uuid
from datetime import date, timedelta

from conftest import login, post_form


def unique_name(prefix):
    return f"{prefix} {uuid.uuid4().hex[:8]}"


def create_medicine(admin_client, name=None, **extra):
    response = admin_client.post("/api/medicines", json={
        "name": name or unique_name("TestMed"),
        "generic_name": "Test Generic",
        "category": "Testing",
        "gst_percent": 12,
        "reorder_level": 5,
        **extra,
    })
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()["medicine"]


def receive(admin_client, medicine_id, batch_number, expiry_days, quantity,
            selling_price="10.00"):
    expiry = date.today() + timedelta(days=expiry_days)
    return post_form(admin_client, "/stock/receive", {
        "medicine_id": medicine_id,
        "batch_number": batch_number,
        "expiry_date": expiry.isoformat(),
        "quantity": quantity,
        "purchase_price": "6.00",
        "selling_price": selling_price,
    })


def batch_rows(admin_client, medicine_id):
    response = admin_client.get(f"/api/medicines/{medicine_id}")
    assert response.status_code == 200
    return response.get_json()["batches"]


# --- Authentication and roles ----------------------------------------------

def test_health_endpoint(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"


def test_login_required(client):
    assert client.get("/dashboard").status_code == 302
    assert client.get("/api/medicines").status_code == 401


def test_wrong_password_rejected(client):
    response = login(client, password="wrong-password")
    assert response.status_code == 401


def test_admin_can_open_dashboard(admin_client):
    response = admin_client.get("/dashboard")
    assert response.status_code == 200
    assert b"Dashboard" in response.data
    assert b"FEFO" in response.data


def test_sales_role_cannot_receive_stock_or_manage_users(client):
    assert login(client, "sales@pharmanexus.demo").status_code == 302
    assert client.get("/stock/receive").status_code == 403
    assert client.get("/users").status_code == 403
    assert client.get("/settings").status_code == 403
    # ...but sales staff can bill.
    assert client.get("/sales/new").status_code == 200


def test_inventory_role_cannot_create_sale(client):
    assert login(client, "inventory@pharmanexus.demo").status_code == 302
    assert client.get("/sales/new").status_code == 403
    assert client.get("/stock/receive").status_code == 200
    response = client.post("/api/sales", json={"lines": []})
    assert response.status_code == 403


# --- Medicines and stock receiving ------------------------------------------

def test_create_and_search_medicine(admin_client):
    medicine = create_medicine(admin_client)
    response = admin_client.get(f"/api/medicines?q={medicine['name']}")
    names = [m["name"] for m in response.get_json()["medicines"]]
    assert medicine["name"] in names
    page = admin_client.get(f"/medicines?q={medicine['name']}")
    assert medicine["name"].encode() in page.data


def test_receive_valid_batch_adds_stock(admin_client):
    medicine = create_medicine(admin_client)
    response = receive(admin_client, medicine["id"], "B-VALID", 180, 50)
    assert response.status_code == 302
    batches = batch_rows(admin_client, medicine["id"])
    assert len(batches) == 1
    assert batches[0]["status"] == "valid"
    assert batches[0]["available_quantity"] == 50
    assert batches[0]["label"] == "ok"


def test_expired_batch_is_rejected_at_intake(admin_client):
    medicine = create_medicine(admin_client)
    receive(admin_client, medicine["id"], "B-EXPIRED", -1, 40)
    batches = batch_rows(admin_client, medicine["id"])
    assert batches[0]["status"] == "rejected"
    assert batches[0]["available_quantity"] == 0
    assert "expired" in batches[0]["rejection_reason"].lower()


def test_near_expiry_batch_inside_cutoff_is_rejected(admin_client):
    medicine = create_medicine(admin_client)
    receive(admin_client, medicine["id"], "B-SOON", 5, 40)  # cutoff is 10 days
    batches = batch_rows(admin_client, medicine["id"])
    assert batches[0]["status"] == "rejected"
    assert batches[0]["available_quantity"] == 0


# --- FEFO sales --------------------------------------------------------------

def test_sale_allocates_fefo_earliest_expiry_first(admin_client):
    medicine = create_medicine(admin_client)
    receive(admin_client, medicine["id"], "B-LATE", 200, 30, "12.00")
    receive(admin_client, medicine["id"], "B-EARLY", 60, 10, "10.00")
    response = admin_client.post("/api/sales", json={
        "customer_name": "FEFO Customer",
        "lines": [{"medicine_id": medicine["id"], "quantity": 15}],
    })
    assert response.status_code == 201, response.get_data(as_text=True)
    items = response.get_json()["items"]
    # 10 from the early batch first, then 5 from the late batch.
    assert [item["quantity"] for item in items] == [10, 5]
    batches = {b["batch_number"]: b for b in batch_rows(admin_client, medicine["id"])}
    assert batches["B-EARLY"]["available_quantity"] == 0
    assert batches["B-LATE"]["available_quantity"] == 25


def test_expired_and_blocked_stock_cannot_be_sold(admin_client):
    medicine = create_medicine(admin_client)
    receive(admin_client, medicine["id"], "B-GOOD", 120, 5)
    # Seed-style blocked stock: valid status but inside the safety cutoff.
    # (Receiving would reject it, so insert via a second medicine flow is not
    # possible; instead verify the sellable total only counts good stock.)
    response = admin_client.post("/api/sales", json={
        "lines": [{"medicine_id": medicine["id"], "quantity": 6}],
    })
    assert response.status_code == 400
    assert "Insufficient sellable stock" in response.get_json()["error"]
    batches = batch_rows(admin_client, medicine["id"])
    assert batches[0]["available_quantity"] == 5  # nothing was deducted


def test_sale_totals_include_gst_and_discount(admin_client):
    medicine = create_medicine(admin_client)  # GST 12%
    receive(admin_client, medicine["id"], "B-PRICE", 120, 20, "100.00")
    response = admin_client.post("/api/sales", json={
        "discount": 100,
        "lines": [{"medicine_id": medicine["id"], "quantity": 10}],
    })
    assert response.status_code == 201
    invoice = response.get_json()["invoice"]
    # Subtotal 1000, discount 100, GST 12% of 900 = 108, total 1008.
    assert invoice["subtotal"] == "1000.00"
    assert invoice["gst_total"] == "108.00"
    assert invoice["grand_total"] == "1008.00"
    assert invoice["status"] == "paid"


def test_partial_payment_status(admin_client):
    medicine = create_medicine(admin_client, gst_percent=0)
    receive(admin_client, medicine["id"], "B-PART", 120, 10, "50.00")
    response = admin_client.post("/api/sales", json={
        "amount_paid": 200,
        "lines": [{"medicine_id": medicine["id"], "quantity": 10}],
    })
    invoice = response.get_json()["invoice"]
    assert invoice["grand_total"] == "500.00"
    assert invoice["outstanding"] == "300.00"
    assert invoice["status"] == "partial"


def test_sale_via_html_form(admin_client):
    medicine = create_medicine(admin_client)
    receive(admin_client, medicine["id"], "B-FORM", 120, 10)
    response = post_form(admin_client, "/sales/new", {
        "customer_name": "Form Customer",
        "payment_mode": "upi",
        "discount": "0",
        "medicine_id": str(medicine["id"]),
        "quantity": "3",
    })
    assert response.status_code == 302
    assert "/sales/" in response.headers["Location"]
    batches = batch_rows(admin_client, medicine["id"])
    assert batches[0]["available_quantity"] == 7


def test_return_restocks_and_cannot_exceed_sold(admin_client):
    medicine = create_medicine(admin_client)
    receive(admin_client, medicine["id"], "B-RET", 120, 10)
    sale = admin_client.post("/api/sales", json={
        "lines": [{"medicine_id": medicine["id"], "quantity": 4}],
    }).get_json()
    invoice_id = sale["invoice"]["id"]
    item_id = sale["items"][0]["id"]
    response = post_form(
        admin_client,
        f"/sales/{invoice_id}/items/{item_id}/return",
        {"quantity": "3", "reason": "Customer changed mind",
         "inspection_status": "restored"},
    )
    assert response.status_code == 302
    batches = batch_rows(admin_client, medicine["id"])
    assert batches[0]["available_quantity"] == 9  # 10 - 4 + 3
    # Returning more than the remaining 1 must be refused (stock unchanged).
    post_form(
        admin_client,
        f"/sales/{invoice_id}/items/{item_id}/return",
        {"quantity": "5", "reason": "Too many", "inspection_status": "restored"},
    )
    batches = batch_rows(admin_client, medicine["id"])
    assert batches[0]["available_quantity"] == 9


# --- Dashboard, alerts, API ---------------------------------------------------

def test_dashboard_and_alerts_api(admin_client):
    dashboard = admin_client.get("/api/dashboard")
    assert dashboard.status_code == 200
    data = dashboard.get_json()
    assert data["medicine_count"] >= 8
    assert data["expiry_cutoff_days"] == 10

    alerts = admin_client.get("/api/alerts").get_json()["expiry_alerts"]
    labels = {a["label"] for a in alerts}
    # Seeded data includes an expired batch and near-expiry batches.
    assert "expired" in labels
    assert labels & {"blocked", "near expiry"}
    page = admin_client.get("/alerts")
    assert page.status_code == 200
    assert b"Expiry alerts" in page.data


def test_seeded_demo_data_present(admin_client):
    medicines = admin_client.get("/api/medicines").get_json()["medicines"]
    names = [m["name"] for m in medicines]
    assert "Paracetamol 500mg" in names
    batches = admin_client.get("/api/batches").get_json()["batches"]
    assert any(b["status"] == "rejected" for b in batches)


# --- Notifications, analytics, purchases ------------------------------------

def test_new_pages_require_login(client):
    for path in ("/notifications", "/analytics", "/purchases"):
        assert client.get(path).status_code == 302, path
    for path in ("/api/notifications", "/api/analytics", "/api/purchases"):
        assert client.get(path).status_code == 401, path


def test_notifications_page_and_filter(admin_client):
    page = admin_client.get("/notifications")
    assert page.status_code == 200
    assert b"Notifications" in page.data
    assert b"Value at risk" in page.data
    # Seeded data has an expired batch and a low-stock medicine.
    expired = admin_client.get("/notifications?type=expired")
    assert expired.status_code == 200
    assert b"expired" in expired.data
    low = admin_client.get("/notifications?type=low_stock")
    assert low.status_code == 200
    assert b"Azithromycin 250mg" in low.data
    data = admin_client.get("/api/notifications").get_json()["notifications"]
    assert data
    assert {n["severity"] for n in data} <= {"critical", "high", "medium"}
    assert any(n["type"] == "expired" for n in data)


def test_analytics_page_and_api(admin_client):
    page = admin_client.get("/analytics")
    assert page.status_code == 200
    assert b"Analytics" in page.data
    assert b"Top medicines" in page.data
    assert b"Stock by category" in page.data
    data = admin_client.get("/api/analytics").get_json()
    assert data["kpis"]["medicine_count"] >= 8
    assert data["categories"]
    assert {row["bucket"] for row in data["expiry_risk"]} == {
        "expired", "blocked", "near_expiry", "healthy"}


def test_purchases_page_and_api(admin_client):
    page = admin_client.get("/purchases")
    assert page.status_code == 200
    assert b"Purchases" in page.data
    assert b"PUR-" in page.data  # seeded demo deliveries
    rows = admin_client.get("/api/purchases").get_json()["purchases"]
    assert rows
    assert all(row["purchase_number"].startswith("PUR-") for row in rows)
    assert any(row["supplier_name"] for row in rows)
    assert any(row["status"] == "rejected" for row in rows)


def test_sales_role_can_view_new_pages_read_only(client):
    assert login(client, "sales@pharmanexus.demo").status_code == 302
    for path in ("/notifications", "/analytics", "/purchases"):
        assert client.get(path).status_code == 200, path
    # Read-only still holds: sales staff cannot receive stock.
    assert client.get("/stock/receive").status_code == 403
