"""Demo data so the app can be explored immediately after setup.

Run with:  flask --app app seed
Safe to run more than once; existing demo records are left alone.
All demo accounts use the password documented in the README. Change or
delete them before using Pharma Nexus for a real pharmacy.
"""
from datetime import date, timedelta

from .auth import hash_password
from .db import get_conn, init_db

DEMO_PASSWORD = "Demo@12345"

ROLES = [
    ("admin", "Full access, including users and settings"),
    ("pharmacist", "Medicines, stock receiving, sales and returns"),
    ("sales", "Billing and sales history"),
    ("inventory", "Medicines and stock receiving"),
    ("viewer", "Read-only access"),
]

USERS = [
    ("System Administrator", "admin@pharmanexus.demo", "admin"),
    ("Demo Pharmacist", "pharm@pharmanexus.demo", "pharmacist"),
    ("Demo Sales Staff", "sales@pharmanexus.demo", "sales"),
    ("Demo Inventory Staff", "inventory@pharmanexus.demo", "inventory"),
]

SUPPLIERS = [
    ("Acme Medical Traders", "Demo Contact", "9000000001", 30),
    ("Delta Health Distributors", "Demo Contact", "9000000002", 45),
    ("Metropharma Supplies", "Demo Contact", "9000000003", 21),
]

# name, generic, category, manufacturer, strength, form, unit, class, reorder
MEDICINES = [
    ("Paracetamol 500mg", "Paracetamol", "Analgesics", "Demo Labs", "500mg", "Tablet", "tablet", "OTC", 100),
    ("Amoxicillin 250mg", "Amoxicillin", "Antibiotics", "Demo Labs", "250mg", "Capsule", "capsule", "Rx", 50),
    ("Metformin 500mg", "Metformin", "Endocrine", "Demo Labs", "500mg", "Tablet", "tablet", "Rx", 80),
    ("Cetirizine 10mg", "Cetirizine", "Antihistamines", "Demo Labs", "10mg", "Tablet", "tablet", "OTC", 60),
    ("Ibuprofen 400mg", "Ibuprofen", "Analgesics", "Demo Labs", "400mg", "Tablet", "tablet", "OTC", 60),
    ("Omeprazole 20mg", "Omeprazole", "Gastrointestinal", "Demo Labs", "20mg", "Capsule", "capsule", "Rx", 40),
    ("Amlodipine 5mg", "Amlodipine", "Cardiovascular", "Demo Labs", "5mg", "Tablet", "tablet", "Rx", 50),
    ("Azithromycin 250mg", "Azithromycin", "Antibiotics", "Demo Labs", "250mg", "Tablet", "tablet", "Rx", 30),
]

# medicine index, batch number, expiry in days, quantity, cost, price, status
BATCHES = [
    (0, "PCM-2401", 120, 500, "1.20", "2.00", "valid"),
    (0, "PCM-2311", 18, 140, "1.10", "2.00", "valid"),      # near expiry, sellable
    (0, "PCM-2309", 7, 90, "1.05", "2.00", "valid"),        # inside cutoff: blocked
    (0, "PCM-2301", -5, 60, "1.00", "2.00", "valid"),       # expired: blocked + alert
    (1, "AMX-2402", 90, 220, "4.50", "7.50", "valid"),
    (2, "MET-2403", 150, 400, "2.80", "4.50", "valid"),
    (3, "CET-2404", 25, 180, "1.60", "3.00", "valid"),      # near expiry
    (4, "IBU-2405", 200, 260, "2.20", "4.00", "valid"),
    (5, "OME-2406", 12, 110, "3.90", "6.50", "valid"),      # near expiry
    (6, "AML-2407", 300, 320, "2.40", "4.20", "valid"),
    (7, "AZI-2408", 60, 25, "9.00", "15.00", "valid"),      # low stock
    (1, "AMX-OLD", 6, 500, "4.20", "7.50", "rejected"),     # rejected at intake
]


def seed():
    init_db()
    today = date.today()
    with get_conn() as conn:
        role_ids = {}
        for name, description in ROLES:
            row = conn.execute(
                """INSERT INTO roles (name, description) VALUES (%s, %s)
                   ON CONFLICT (name) DO UPDATE SET description = EXCLUDED.description
                   RETURNING id""",
                (name, description),
            ).fetchone()
            role_ids[name] = row["id"]

        conn.execute(
            """INSERT INTO settings (key, value) VALUES
               ('expiry_safety_cutoff_days', '10'), ('company_name', 'Pharma Nexus')
               ON CONFLICT (key) DO NOTHING"""
        )

        user_ids = {}
        for name, email, role in USERS:
            row = conn.execute(
                """INSERT INTO users (name, email, password_hash, role_id)
                   VALUES (%s, %s, %s, %s)
                   ON CONFLICT (email) DO UPDATE SET password_hash = EXCLUDED.password_hash
                   RETURNING id""",
                (name, email, hash_password(DEMO_PASSWORD), role_ids[role]),
            ).fetchone()
            user_ids[role] = row["id"]

        supplier_ids = []
        for name, contact, phone, terms in SUPPLIERS:
            existing = conn.execute(
                "SELECT id FROM suppliers WHERE name = %s", (name,)
            ).fetchone()
            if existing:
                supplier_ids.append(existing["id"])
            else:
                row = conn.execute(
                    """INSERT INTO suppliers
                       (name, contact_person, phone, payment_terms_days)
                       VALUES (%s,%s,%s,%s) RETURNING id""",
                    (name, contact, phone, terms),
                ).fetchone()
                supplier_ids.append(row["id"])

        medicine_ids = []
        for name, generic, category, maker, strength, form, unit, rx, reorder in MEDICINES:
            existing = conn.execute(
                "SELECT id FROM medicines WHERE name = %s", (name,)
            ).fetchone()
            if existing:
                medicine_ids.append(existing["id"])
                continue
            row = conn.execute(
                """INSERT INTO medicines
                   (name, generic_name, category, manufacturer, strength,
                    dosage_form, unit, prescription_class, reorder_level, gst_percent)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,12) RETURNING id""",
                (name, generic, category, maker, strength, form, unit, rx, reorder),
            ).fetchone()
            medicine_ids.append(row["id"])

        def make_purchase(index, supplier_id, status):
            """One purchase record per demo delivery, like receive_stock."""
            count = conn.execute(
                "SELECT count(*) AS c FROM purchases").fetchone()["c"]
            return conn.execute(
                """INSERT INTO purchases
                   (purchase_number, supplier_id, received_date,
                    invoice_reference, status, created_by)
                   VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                (f"PUR-{today.year}-{count + 1:05d}", supplier_id,
                 today - timedelta(days=7), f"DEMO-INV-{index + 1:03d}",
                 "rejected" if status == "rejected" else "received",
                 user_ids["inventory"]),
            ).fetchone()["id"]

        for index, (med, batch_no, expiry_days, qty, cost, price, status) in enumerate(BATCHES):
            supplier_id = supplier_ids[index % len(supplier_ids)]
            existing = conn.execute(
                """SELECT id, purchase_id FROM batches
                   WHERE medicine_id = %s AND batch_number = %s""",
                (medicine_ids[med], batch_no),
            ).fetchone()
            if existing:
                # Backfill purchases for demo batches seeded before the
                # purchases page existed, so the list is never empty.
                if not existing["purchase_id"]:
                    conn.execute(
                        "UPDATE batches SET purchase_id = %s WHERE id = %s",
                        (make_purchase(index, supplier_id, status),
                         existing["id"]),
                    )
                continue
            expiry = today + timedelta(days=expiry_days)
            row = conn.execute(
                """INSERT INTO batches
                   (medicine_id, purchase_id, supplier_id, batch_number,
                    manufacturing_date, expiry_date, received_date,
                    purchase_quantity, available_quantity, purchase_price,
                    selling_price, status, rejection_reason)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   RETURNING id""",
                (medicine_ids[med],
                 make_purchase(index, supplier_id, status), supplier_id,
                 batch_no, expiry - timedelta(days=365), expiry,
                 today - timedelta(days=7), qty,
                 0 if status == "rejected" else qty, cost, price, status,
                 "Rejected at intake: inside expiry safety cutoff."
                 if status == "rejected" else ""),
            ).fetchone()
            if status == "valid":
                conn.execute(
                    """INSERT INTO stock_movements
                       (medicine_id, batch_id, movement_type, quantity, reference, user_id)
                       VALUES (%s,%s,'purchase_received',%s,'demo-seed',%s)""",
                    (medicine_ids[med], row["id"], qty, user_ids["admin"]),
                )

    # A few demo sales (only on a fresh database) so the dashboard and
    # analytics show real revenue. Runs after the seed transaction commits
    # because create_sale opens its own connection and allocates FEFO.
    from . import services
    from .db import query_one
    if not query_one("SELECT id FROM sales_invoices LIMIT 1"):
        demo_sales = [
            ("Demo Customer", "upi",
             [(medicine_ids[0], 20), (medicine_ids[3], 10)]),
            ("Demo Customer", "cash", [(medicine_ids[1], 5)]),
            ("Demo Customer", "card",
             [(medicine_ids[2], 15), (medicine_ids[4], 8)]),
        ]
        for customer, payment_mode, lines in demo_sales:
            services.create_sale(
                user_id=user_ids["sales"], customer_name=customer,
                customer_mobile="", payment_mode=payment_mode, discount=0,
                amount_paid=None,
                lines=[{"medicine_id": med_id, "quantity": qty}
                       for med_id, qty in lines],
            )
    return "Demo data ready. Log in as admin@pharmanexus.demo (see README)."
