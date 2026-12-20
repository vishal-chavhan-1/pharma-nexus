"""HTML pages for Pharma Nexus (server-rendered templates)."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from flask import (Blueprint, abort, flash, g, redirect, render_template,
                   request, session, url_for)

from . import services
from .auth import (can, hash_password, login_required, permission_required,
                   verify_password)
from .db import audit, execute, expiry_cutoff_days, query_all, query_one

bp = Blueprint("views", __name__)


def parse_date(value):
    value = (value or "").strip()
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%d").date()


def parse_decimal(value, default="0"):
    try:
        return Decimal(str(value).strip() or default)
    except InvalidOperation:
        raise services.StockError(f"'{value}' is not a valid amount.")


def parse_int(value, label):
    try:
        return int(str(value).strip())
    except ValueError:
        raise services.StockError(f"{label} must be a whole number.")


# ---------------------------------------------------------------------------
# Login / logout
# ---------------------------------------------------------------------------

@bp.route("/")
def home():
    return redirect(url_for("views.dashboard" if g.user else "views.login"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("views.dashboard"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = query_one(
            """SELECT u.*, r.name AS role FROM users u
               JOIN roles r ON r.id = u.role_id WHERE lower(u.email) = %s""",
            (email,),
        )
        if not user or not user["is_active"] or not verify_password(
            password, user["password_hash"]
        ):
            audit(user["id"] if user else None, "login_failed", "user", email)
            flash("Invalid email or password.", "error")
            return render_template("login.html"), 401
        session.clear()
        session["user_id"] = user["id"]
        execute("UPDATE users SET last_login_at = now() WHERE id = %s", (user["id"],))
        audit(user["id"], "login", "user", user["id"])
        next_url = request.args.get("next") or url_for("views.dashboard")
        if not next_url.startswith("/"):
            next_url = url_for("views.dashboard")
        return redirect(next_url)
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("views.login"))


# ---------------------------------------------------------------------------
# Dashboard and alerts
# ---------------------------------------------------------------------------

@bp.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html", stats=services.dashboard_stats())


@bp.route("/alerts")
@login_required
def alerts():
    return render_template(
        "alerts.html",
        alerts=services.expiry_alerts(),
        low_stock=services.low_stock(),
        cutoff=expiry_cutoff_days(),
    )


NOTIFICATION_TYPES = ("expired", "blocked", "near_expiry", "low_stock")


@bp.route("/notifications")
@login_required
def notifications():
    items = services.notifications()
    counts = {kind: sum(1 for item in items if item["type"] == kind)
              for kind in NOTIFICATION_TYPES}
    selected = request.args.get("type", "")
    if selected not in NOTIFICATION_TYPES:
        selected = ""
    shown = [item for item in items
             if not selected or item["type"] == selected]
    value_at_risk = sum(
        (item["value_at_risk"] for item in items if item["type"] != "low_stock"),
        Decimal("0"),
    )
    return render_template(
        "notifications.html",
        notifications=shown,
        counts=counts,
        total=len(items),
        selected=selected,
        value_at_risk=value_at_risk,
        cutoff=expiry_cutoff_days(),
    )


@bp.route("/analytics")
@login_required
def analytics():
    return render_template("analytics.html", data=services.analytics())


@bp.route("/purchases")
@login_required
def purchases():
    rows = services.purchases_list()
    return render_template(
        "purchases.html",
        purchases=rows,
        total_cost=sum((row["total_cost"] for row in rows), Decimal("0")),
        received_count=sum(1 for row in rows if row["status"] == "received"),
        rejected_count=sum(1 for row in rows if row["status"] == "rejected"),
    )


# ---------------------------------------------------------------------------
# Medicines
# ---------------------------------------------------------------------------

MEDICINE_FIELDS = [
    "name", "generic_name", "brand_name", "category", "manufacturer",
    "strength", "dosage_form", "pack_size", "unit", "sku",
    "prescription_class", "description",
]


def medicine_form_values():
    values = {f: request.form.get(f, "").strip() for f in MEDICINE_FIELDS}
    values["unit"] = values["unit"] or "tablet"
    values["prescription_class"] = values["prescription_class"] or "OTC"
    values["gst_percent"] = parse_decimal(request.form.get("gst_percent", "12"))
    values["reorder_level"] = parse_int(request.form.get("reorder_level", "0"),
                                         "Reorder level")
    if not values["name"]:
        raise services.StockError("Medicine name is required.")
    if values["gst_percent"] < 0 or values["reorder_level"] < 0:
        raise services.StockError("GST and reorder level cannot be negative.")
    return values


@bp.route("/medicines")
@login_required
def medicines():
    search = request.args.get("q", "").strip()
    rows = query_all(
        """SELECT m.*,
                  COALESCE(sum(b.available_quantity) FILTER
                           (WHERE b.status = 'valid'), 0) AS stock,
                  count(b.id) FILTER (WHERE b.status = 'valid'
                                      AND b.available_quantity > 0) AS batch_count
           FROM medicines m LEFT JOIN batches b ON b.medicine_id = m.id
           WHERE (%s = '' OR m.name ILIKE %s OR m.generic_name ILIKE %s
                  OR m.brand_name ILIKE %s OR m.category ILIKE %s OR m.sku ILIKE %s)
           GROUP BY m.id ORDER BY m.is_active DESC, m.name""",
        (search, f"%{search}%", f"%{search}%", f"%{search}%",
         f"%{search}%", f"%{search}%"),
    )
    return render_template("medicines.html", medicines=rows, search=search)


@bp.route("/medicines/new", methods=["GET", "POST"])
@permission_required("medicines.write")
def medicine_new():
    if request.method == "POST":
        try:
            values = medicine_form_values()
        except services.StockError as exc:
            flash(str(exc), "error")
            return render_template("medicine_form.html", medicine=request.form,
                                   title="Add medicine"), 400
        columns = ", ".join(values)
        placeholders = ", ".join(["%s"] * len(values))
        row = execute(
            f"INSERT INTO medicines ({columns}) VALUES ({placeholders}) RETURNING id",
            tuple(values.values()),
        )
        audit(g.user["id"], "create", "medicine", row["id"], values["name"])
        flash(f"Medicine '{values['name']}' added.", "success")
        return redirect(url_for("views.medicine_detail", medicine_id=row["id"]))
    return render_template("medicine_form.html", medicine={}, title="Add medicine")


@bp.route("/medicines/<int:medicine_id>")
@login_required
def medicine_detail(medicine_id):
    medicine = query_one("SELECT * FROM medicines WHERE id = %s", (medicine_id,))
    if not medicine:
        abort(404)
    batches = query_all(
        "SELECT * FROM batches WHERE medicine_id = %s ORDER BY expiry_date",
        (medicine_id,),
    )
    cutoff = expiry_cutoff_days()
    for batch in batches:
        batch["days_remaining"] = services.days_remaining(batch["expiry_date"])
        batch["label"] = services.batch_status_label(batch, cutoff)
    movements = query_all(
        """SELECT * FROM stock_movements WHERE medicine_id = %s
           ORDER BY created_at DESC, id DESC LIMIT 20""",
        (medicine_id,),
    )
    return render_template("medicine_detail.html", medicine=medicine,
                           batches=batches, movements=movements, cutoff=cutoff)


@bp.route("/medicines/<int:medicine_id>/edit", methods=["GET", "POST"])
@permission_required("medicines.write")
def medicine_edit(medicine_id):
    medicine = query_one("SELECT * FROM medicines WHERE id = %s", (medicine_id,))
    if not medicine:
        abort(404)
    if request.method == "POST":
        try:
            values = medicine_form_values()
        except services.StockError as exc:
            flash(str(exc), "error")
            return render_template("medicine_form.html", medicine=request.form,
                                   title="Edit medicine"), 400
        assignments = ", ".join(f"{key} = %s" for key in values)
        execute(
            f"UPDATE medicines SET {assignments}, updated_at = now() WHERE id = %s",
            (*values.values(), medicine_id),
        )
        audit(g.user["id"], "update", "medicine", medicine_id, values["name"])
        flash("Medicine updated.", "success")
        return redirect(url_for("views.medicine_detail", medicine_id=medicine_id))
    return render_template("medicine_form.html", medicine=medicine,
                           title="Edit medicine")


@bp.route("/medicines/<int:medicine_id>/toggle", methods=["POST"])
@permission_required("medicines.write")
def medicine_toggle(medicine_id):
    execute(
        "UPDATE medicines SET is_active = NOT is_active WHERE id = %s",
        (medicine_id,),
    )
    flash("Medicine status changed.", "success")
    return redirect(url_for("views.medicines"))


# ---------------------------------------------------------------------------
# Batches and receiving stock
# ---------------------------------------------------------------------------

@bp.route("/batches")
@login_required
def batches():
    status = request.args.get("status", "")
    rows = query_all(
        """SELECT b.*, m.name AS medicine_name, m.unit,
                  s.name AS supplier_name
           FROM batches b
           JOIN medicines m ON m.id = b.medicine_id
           LEFT JOIN suppliers s ON s.id = b.supplier_id
           WHERE (%s = '' OR b.status = %s)
           ORDER BY b.expiry_date ASC""",
        (status, status),
    )
    cutoff = expiry_cutoff_days()
    for row in rows:
        row["days_remaining"] = services.days_remaining(row["expiry_date"])
        row["label"] = services.batch_status_label(row, cutoff)
    return render_template("batches.html", batches=rows, status=status,
                           cutoff=cutoff)


@bp.route("/stock/receive", methods=["GET", "POST"])
@permission_required("stock.receive")
def receive_stock():
    medicines_list = query_all(
        "SELECT * FROM medicines WHERE is_active ORDER BY name"
    )
    suppliers_list = query_all(
        "SELECT * FROM suppliers WHERE is_active ORDER BY name"
    )
    if request.method == "POST":
        try:
            batch_id, accepted, message = services.receive_stock(
                user_id=g.user["id"],
                supplier_id=int(request.form["supplier_id"])
                if request.form.get("supplier_id") else None,
                medicine_id=int(request.form["medicine_id"]),
                batch_number=request.form.get("batch_number", ""),
                manufacturing_date=parse_date(request.form.get("manufacturing_date")),
                expiry_date=parse_date(request.form.get("expiry_date")),
                quantity=parse_int(request.form.get("quantity", ""), "Quantity"),
                purchase_price=parse_decimal(request.form.get("purchase_price")),
                selling_price=parse_decimal(request.form.get("selling_price")),
                invoice_reference=request.form.get("invoice_reference", "").strip(),
            )
        except (services.StockError, ValueError) as exc:
            flash(str(exc), "error")
            return render_template("receive_stock.html", medicines=medicines_list,
                                   suppliers=suppliers_list, form=request.form,
                                   cutoff=expiry_cutoff_days()), 400
        audit(g.user["id"], "receive_stock", "batch", batch_id, message)
        flash(message, "success" if accepted else "error")
        return redirect(url_for("views.batches"))
    return render_template("receive_stock.html", medicines=medicines_list,
                           suppliers=suppliers_list, form={},
                           cutoff=expiry_cutoff_days())


# ---------------------------------------------------------------------------
# Suppliers
# ---------------------------------------------------------------------------

@bp.route("/suppliers", methods=["GET", "POST"])
@login_required
def suppliers():
    if request.method == "POST":
        if not can("suppliers.write"):
            abort(403)
        name = request.form.get("name", "").strip()
        if not name:
            flash("Supplier name is required.", "error")
        else:
            execute(
                """INSERT INTO suppliers
                   (name, contact_person, phone, email, address, payment_terms_days)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (name, request.form.get("contact_person", "").strip(),
                 request.form.get("phone", "").strip(),
                 request.form.get("email", "").strip(),
                 request.form.get("address", "").strip(),
                 parse_int(request.form.get("payment_terms_days", "30"),
                           "Payment terms")),
            )
            flash(f"Supplier '{name}' added.", "success")
        return redirect(url_for("views.suppliers"))
    rows = query_all("SELECT * FROM suppliers ORDER BY is_active DESC, name")
    return render_template("suppliers.html", suppliers=rows)


# ---------------------------------------------------------------------------
# Sales
# ---------------------------------------------------------------------------

@bp.route("/sales")
@login_required
def sales():
    rows = query_all(
        """SELECT inv.*, u.name AS created_by_name,
                  count(si.id) AS line_count
           FROM sales_invoices inv
           LEFT JOIN users u ON u.id = inv.created_by
           LEFT JOIN sales_items si ON si.invoice_id = inv.id
           GROUP BY inv.id, u.name
           ORDER BY inv.created_at DESC, inv.id DESC LIMIT 100"""
    )
    return render_template("sales.html", sales=rows)


@bp.route("/sales/new", methods=["GET", "POST"])
@permission_required("sales.create")
def sale_new():
    medicines_list = query_all(
        """SELECT m.*,
                  COALESCE(sum(b.available_quantity) FILTER
                    (WHERE b.status = 'valid'
                     AND b.expiry_date > CURRENT_DATE + %s::int), 0) AS sellable
           FROM medicines m LEFT JOIN batches b ON b.medicine_id = m.id
           WHERE m.is_active GROUP BY m.id ORDER BY m.name""",
        (expiry_cutoff_days(),),
    )
    if request.method == "POST":
        try:
            medicine_ids = request.form.getlist("medicine_id")
            quantities = request.form.getlist("quantity")
            lines = [
                {"medicine_id": int(mid), "quantity": parse_int(qty, "Quantity")}
                for mid, qty in zip(medicine_ids, quantities) if mid
            ]
            amount_paid = request.form.get("amount_paid", "").strip()
            invoice_id = services.create_sale(
                user_id=g.user["id"],
                customer_name=request.form.get("customer_name", "").strip(),
                customer_mobile=request.form.get("customer_mobile", "").strip(),
                payment_mode=request.form.get("payment_mode", "cash"),
                discount=parse_decimal(request.form.get("discount")),
                amount_paid=parse_decimal(amount_paid) if amount_paid else None,
                lines=lines,
            )
        except (services.StockError, ValueError) as exc:
            flash(str(exc), "error")
            return render_template("sale_new.html", medicines=medicines_list,
                                   form=request.form,
                                   cutoff=expiry_cutoff_days()), 400
        audit(g.user["id"], "create", "sale", invoice_id)
        flash("Sale completed. Stock was allocated FEFO (earliest expiry first).",
              "success")
        return redirect(url_for("views.sale_detail", invoice_id=invoice_id))
    return render_template("sale_new.html", medicines=medicines_list, form={},
                           cutoff=expiry_cutoff_days())


@bp.route("/sales/<int:invoice_id>")
@login_required
def sale_detail(invoice_id):
    invoice = query_one(
        """SELECT inv.*, u.name AS created_by_name FROM sales_invoices inv
           LEFT JOIN users u ON u.id = inv.created_by WHERE inv.id = %s""",
        (invoice_id,),
    )
    if not invoice:
        abort(404)
    items = query_all(
        """SELECT si.*, m.name AS medicine_name, m.unit, b.batch_number,
                  b.expiry_date,
                  COALESCE((SELECT sum(r.quantity) FROM returns r
                            WHERE r.sales_item_id = si.id), 0) AS returned_qty
           FROM sales_items si
           JOIN medicines m ON m.id = si.medicine_id
           JOIN batches b ON b.id = si.batch_id
           WHERE si.invoice_id = %s ORDER BY si.id""",
        (invoice_id,),
    )
    return render_template("sale_detail.html", invoice=invoice, items=items)


@bp.route("/sales/<int:invoice_id>/items/<int:item_id>/return", methods=["POST"])
@permission_required("sales.return")
def sale_return(invoice_id, item_id):
    try:
        refund = services.record_return(
            user_id=g.user["id"],
            invoice_id=invoice_id,
            sales_item_id=item_id,
            quantity=parse_int(request.form.get("quantity", ""), "Quantity"),
            reason=request.form.get("reason", "").strip(),
            inspection_status=request.form.get("inspection_status", "restored"),
        )
    except services.StockError as exc:
        flash(str(exc), "error")
        return redirect(url_for("views.sale_detail", invoice_id=invoice_id))
    audit(g.user["id"], "return", "sale", invoice_id, f"refund {refund}")
    flash(f"Return recorded. Refund amount: ₹{refund}.", "success")
    return redirect(url_for("views.sale_detail", invoice_id=invoice_id))


# ---------------------------------------------------------------------------
# Admin: users and settings
# ---------------------------------------------------------------------------

@bp.route("/users", methods=["GET", "POST"])
@permission_required("users.manage")
def users():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        role_id = request.form.get("role_id")
        if not name or not email or len(password) < 8:
            flash("Name, email and a password of at least 8 characters are required.",
                  "error")
        elif query_one("SELECT id FROM users WHERE lower(email) = %s", (email,)):
            flash("A user with this email already exists.", "error")
        else:
            execute(
                """INSERT INTO users (name, email, password_hash, role_id)
                   VALUES (%s,%s,%s,%s)""",
                (name, email, hash_password(password), int(role_id)),
            )
            audit(g.user["id"], "create", "user", email)
            flash(f"User '{name}' created.", "success")
        return redirect(url_for("views.users"))
    rows = query_all(
        """SELECT u.*, r.name AS role FROM users u
           JOIN roles r ON r.id = u.role_id ORDER BY u.name"""
    )
    roles = query_all("SELECT * FROM roles ORDER BY id")
    return render_template("users.html", users=rows, roles=roles)


@bp.route("/users/<int:user_id>/toggle", methods=["POST"])
@permission_required("users.manage")
def user_toggle(user_id):
    if user_id == g.user["id"]:
        flash("You cannot deactivate your own account.", "error")
    else:
        execute("UPDATE users SET is_active = NOT is_active WHERE id = %s",
                (user_id,))
        flash("User status changed.", "success")
    return redirect(url_for("views.users"))


@bp.route("/settings", methods=["GET", "POST"])
@permission_required("settings.manage")
def settings():
    if request.method == "POST":
        try:
            cutoff = parse_int(request.form.get("expiry_safety_cutoff_days", ""),
                               "Expiry cutoff")
            if cutoff < 0 or cutoff > 90:
                raise services.StockError("Expiry cutoff must be between 0 and 90 days.")
        except services.StockError as exc:
            flash(str(exc), "error")
            return redirect(url_for("views.settings"))
        execute(
            """INSERT INTO settings (key, value) VALUES ('expiry_safety_cutoff_days', %s)
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
            (str(cutoff),),
        )
        audit(g.user["id"], "update", "settings", "expiry_safety_cutoff_days",
              str(cutoff))
        flash("Settings saved.", "success")
        return redirect(url_for("views.settings"))
    return render_template("settings.html", cutoff=expiry_cutoff_days(),
                           today=date.today())
