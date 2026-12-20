"""Small JSON REST API for core Pharma Nexus resources.

All endpoints except /api/health need a logged-in session (same login as the
web pages). Responses are plain JSON; money values are returned as strings
to avoid floating-point rounding surprises.
"""
from datetime import date, datetime
from decimal import Decimal

from flask import Blueprint, g, jsonify, request

from . import services
from .auth import login_required, permission_required
from .db import expiry_cutoff_days, query_all, query_one

bp = Blueprint("api", __name__, url_prefix="/api")


def clean(row):
    if row is None:
        return None
    result = {}
    for key, value in dict(row).items():
        if isinstance(value, Decimal):
            result[key] = str(value)
        elif isinstance(value, (date, datetime)):
            result[key] = value.isoformat()
        else:
            result[key] = value
    return result


@bp.route("/health")
def health():
    try:
        query_one("SELECT 1 AS ok")
        return jsonify(status="ok", database="connected")
    except Exception:
        return jsonify(status="error", database="unreachable"), 503


@bp.route("/dashboard")
@login_required
def dashboard():
    stats = services.dashboard_stats()
    return jsonify(
        medicine_count=stats["medicine_count"],
        stock_units=int(stats["stock_units"]),
        stock_value=str(stats["stock_value"]),
        revenue_30d=str(stats["revenue_30d"]),
        sold_units_30d=int(stats["sold_units_30d"]),
        expired_batches=stats["expired_batches"],
        expiring_batches=stats["expiring_batches"],
        expiry_cutoff_days=stats["cutoff_days"],
    )


@bp.route("/medicines", methods=["GET"])
@login_required
def medicines():
    search = request.args.get("q", "").strip()
    rows = query_all(
        """SELECT m.*,
                  COALESCE(sum(b.available_quantity) FILTER
                           (WHERE b.status = 'valid'), 0) AS stock
           FROM medicines m LEFT JOIN batches b ON b.medicine_id = m.id
           WHERE (%s = '' OR m.name ILIKE %s OR m.generic_name ILIKE %s)
           GROUP BY m.id ORDER BY m.name""",
        (search, f"%{search}%", f"%{search}%"),
    )
    return jsonify(medicines=[clean(r) for r in rows])


@bp.route("/medicines", methods=["POST"])
@permission_required("medicines.write")
def medicine_create():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    if not name:
        return jsonify(error="Medicine name is required."), 400
    row = query_one(
        """INSERT INTO medicines
           (name, generic_name, category, manufacturer, strength, dosage_form,
            unit, gst_percent, prescription_class, reorder_level)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (name, data.get("generic_name", ""), data.get("category", ""),
         data.get("manufacturer", ""), data.get("strength", ""),
         data.get("dosage_form", ""), data.get("unit", "tablet"),
         data.get("gst_percent", 12), data.get("prescription_class", "OTC"),
         data.get("reorder_level", 0)),
    )
    return jsonify(medicine=clean(row)), 201


@bp.route("/medicines/<int:medicine_id>")
@login_required
def medicine_detail(medicine_id):
    medicine = query_one("SELECT * FROM medicines WHERE id = %s", (medicine_id,))
    if not medicine:
        return jsonify(error="Medicine not found."), 404
    batches = query_all(
        "SELECT * FROM batches WHERE medicine_id = %s ORDER BY expiry_date",
        (medicine_id,),
    )
    cutoff = expiry_cutoff_days()
    for batch in batches:
        batch["days_remaining"] = services.days_remaining(batch["expiry_date"])
        batch["label"] = services.batch_status_label(batch, cutoff)
    return jsonify(medicine=clean(medicine),
                   batches=[clean(b) for b in batches])


@bp.route("/batches")
@login_required
def batches():
    rows = query_all(
        """SELECT b.*, m.name AS medicine_name FROM batches b
           JOIN medicines m ON m.id = b.medicine_id
           ORDER BY b.expiry_date ASC"""
    )
    cutoff = expiry_cutoff_days()
    for row in rows:
        row["days_remaining"] = services.days_remaining(row["expiry_date"])
        row["label"] = services.batch_status_label(row, cutoff)
    return jsonify(batches=[clean(r) for r in rows])


@bp.route("/alerts")
@login_required
def alerts():
    return jsonify(
        expiry_alerts=[clean(r) for r in services.expiry_alerts()],
        low_stock=[clean(r) for r in services.low_stock()],
    )


@bp.route("/sales", methods=["GET"])
@login_required
def sales():
    rows = query_all(
        "SELECT * FROM sales_invoices ORDER BY created_at DESC, id DESC LIMIT 100"
    )
    return jsonify(sales=[clean(r) for r in rows])


@bp.route("/sales", methods=["POST"])
@permission_required("sales.create")
def sale_create():
    """Create a sale. Body example:
    {"customer_name": "Demo", "payment_mode": "cash", "discount": 0,
     "lines": [{"medicine_id": 1, "quantity": 10}]}
    Stock is allocated FEFO; expired/near-expiry batches are blocked.
    """
    data = request.get_json(silent=True) or {}
    try:
        lines = [
            {"medicine_id": int(line["medicine_id"]),
             "quantity": int(line["quantity"])}
            for line in data.get("lines", [])
        ]
        invoice_id = services.create_sale(
            user_id=g.user["id"],
            customer_name=data.get("customer_name", "Walk-in Customer"),
            customer_mobile=data.get("customer_mobile", ""),
            payment_mode=data.get("payment_mode", "cash"),
            discount=data.get("discount", 0),
            amount_paid=data.get("amount_paid"),
            lines=lines,
        )
    except (services.StockError, ValueError, KeyError, TypeError) as exc:
        return jsonify(error=str(exc)), 400
    invoice = query_one("SELECT * FROM sales_invoices WHERE id = %s", (invoice_id,))
    items = query_all(
        "SELECT * FROM sales_items WHERE invoice_id = %s ORDER BY id",
        (invoice_id,),
    )
    return jsonify(invoice=clean(invoice),
                   items=[clean(i) for i in items]), 201


@bp.route("/sales/<int:invoice_id>")
@login_required
def sale_detail(invoice_id):
    invoice = query_one("SELECT * FROM sales_invoices WHERE id = %s", (invoice_id,))
    if not invoice:
        return jsonify(error="Sale not found."), 404
    items = query_all(
        """SELECT si.*, m.name AS medicine_name, b.batch_number, b.expiry_date
           FROM sales_items si
           JOIN medicines m ON m.id = si.medicine_id
           JOIN batches b ON b.id = si.batch_id
           WHERE si.invoice_id = %s ORDER BY si.id""",
        (invoice_id,),
    )
    return jsonify(invoice=clean(invoice), items=[clean(i) for i in items])


@bp.route("/notifications")
@login_required
def notifications():
    items = services.notifications()
    selected = request.args.get("type", "")
    if selected:
        items = [item for item in items if item["type"] == selected]
    return jsonify(notifications=[clean(item) for item in items])


@bp.route("/purchases")
@login_required
def purchases():
    return jsonify(purchases=[clean(row) for row in services.purchases_list()])


@bp.route("/analytics")
@login_required
def analytics():
    data = services.analytics()
    stats = data["stats"]
    return jsonify(
        kpis={
            "medicine_count": stats["medicine_count"],
            "stock_units": int(stats["stock_units"]),
            "stock_value": str(stats["stock_value"]),
            "revenue_30d": str(stats["revenue_30d"]),
            "sold_units_30d": int(stats["sold_units_30d"]),
            "expired_batches": stats["expired_batches"],
            "expiring_batches": stats["expiring_batches"],
            "expiry_cutoff_days": stats["cutoff_days"],
        },
        top_medicines=[clean(row) for row in data["top_medicines"]],
        categories=[clean(row) for row in data["categories"]],
        expiry_risk=[clean(row) for row in data["expiry_risk"]],
        daily_revenue=[clean(row) for row in data["daily_revenue"]],
        payment_modes=[clean(row) for row in data["payment_modes"]],
        low_stock=[clean(row) for row in data["low_stock"]],
        recent_sales=[clean(row) for row in data["recent_sales"]],
    )
