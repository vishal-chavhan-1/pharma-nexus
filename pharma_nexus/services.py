"""Core pharmacy business logic: FEFO allocation, expiry rules, sales,
stock receiving, dashboard figures and expiry alerts.

Kept separate from the web routes so the rules are easy to read and test.
"""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from .db import get_conn, query_all, query_one, expiry_cutoff_days


def money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class StockError(Exception):
    """Raised when a sale or intake cannot be completed safely."""


# ---------------------------------------------------------------------------
# Expiry rules
# ---------------------------------------------------------------------------

def days_remaining(expiry_date, today=None):
    today = today or date.today()
    return (expiry_date - today).days


def batch_status_label(batch, cutoff_days, today=None):
    """Human label: expired / blocked (near expiry) / near expiry / ok."""
    remaining = days_remaining(batch["expiry_date"], today)
    if batch["status"] == "rejected":
        return "rejected"
    if remaining < 0:
        return "expired"
    if remaining <= cutoff_days:
        return "blocked"
    if remaining <= 30:
        return "near expiry"
    return "ok"


def validate_intake(expiry_date, manufacturing_date, cutoff_days, today=None):
    """Return an error message if a batch must be rejected, else None.

    Rule: expiry date is required, manufacturing must be before expiry, and a
    batch that is expired or expires within the safety cutoff never enters
    sellable inventory.
    """
    today = today or date.today()
    if expiry_date is None:
        return "Expiry date is required for a batch."
    if manufacturing_date and manufacturing_date >= expiry_date:
        return "Manufacturing date must be earlier than the expiry date."
    remaining = days_remaining(expiry_date, today)
    if remaining < 0:
        return f"Batch expired on {expiry_date.isoformat()} and cannot be received."
    if remaining <= cutoff_days:
        return (
            f"Batch expires in {remaining} day(s), inside the {cutoff_days}-day "
            "safety cutoff, so it was rejected."
        )
    return None


# ---------------------------------------------------------------------------
# FEFO allocation (First Expiry, First Out)
# ---------------------------------------------------------------------------

def sellable_batches(conn, medicine_id, cutoff_days, today=None, for_update=False):
    """Valid batches that may be sold today, earliest expiry first."""
    today = today or date.today()
    sql = """
        SELECT * FROM batches
        WHERE medicine_id = %s AND status = 'valid' AND available_quantity > 0
          AND expiry_date > %s + %s::int
        ORDER BY expiry_date ASC, id ASC
    """
    if for_update:
        sql += " FOR UPDATE"
    return conn.execute(sql, (medicine_id, today, cutoff_days)).fetchall()


def allocate_fefo(batches, requested_qty):
    """Split a requested quantity across batches, earliest expiry first."""
    if requested_qty <= 0:
        raise StockError("Quantity must be greater than zero.")
    available = sum(b["available_quantity"] for b in batches)
    if available < requested_qty:
        raise StockError(
            f"Insufficient sellable stock: requested {requested_qty}, "
            f"available {available}. Expired and near-expiry batches are blocked."
        )
    allocations, left = [], requested_qty
    for batch in batches:
        if left == 0:
            break
        take = min(batch["available_quantity"], left)
        allocations.append({"batch": batch, "quantity": take})
        left -= take
    return allocations


# ---------------------------------------------------------------------------
# Sales
# ---------------------------------------------------------------------------

def create_sale(user_id, customer_name, customer_mobile, payment_mode,
                discount, amount_paid, lines, today=None):
    """Create an invoice, allocating every line with FEFO in one transaction.

    lines: list of {"medicine_id": int, "quantity": int}
    Returns the new invoice id. Raises StockError on any problem; nothing is
    saved in that case.
    """
    today = today or date.today()
    cutoff = expiry_cutoff_days()
    if not lines:
        raise StockError("Add at least one medicine to the sale.")
    discount = money(discount or 0)
    if discount < 0:
        raise StockError("Discount cannot be negative.")

    with get_conn() as conn:
        prepared = []
        subtotal = Decimal("0")
        for line in lines:
            medicine = conn.execute(
                "SELECT * FROM medicines WHERE id = %s AND is_active",
                (line["medicine_id"],),
            ).fetchone()
            if not medicine:
                raise StockError("One of the selected medicines was not found.")
            batches = sellable_batches(conn, medicine["id"], cutoff, today,
                                       for_update=True)
            try:
                allocations = allocate_fefo(batches, int(line["quantity"]))
            except StockError as exc:
                raise StockError(f"{medicine['name']}: {exc}") from exc
            for alloc in allocations:
                unit_price = money(alloc["batch"]["selling_price"])
                line_base = money(unit_price * alloc["quantity"])
                subtotal += line_base
                prepared.append({
                    "medicine": medicine,
                    "batch": alloc["batch"],
                    "quantity": alloc["quantity"],
                    "unit_price": unit_price,
                    "base": line_base,
                })
        if discount > subtotal:
            raise StockError("Discount cannot be more than the subtotal.")

        # Share the invoice discount across lines in proportion to their value,
        # then charge GST on each discounted line.
        gst_total = Decimal("0")
        remaining_discount = discount
        for index, item in enumerate(prepared):
            if index == len(prepared) - 1:
                share = remaining_discount
            elif subtotal > 0:
                share = money(discount * item["base"] / subtotal)
                remaining_discount -= share
            else:
                share = Decimal("0")
            taxable = item["base"] - share
            item["gst_percent"] = money(item["medicine"]["gst_percent"])
            item["gst_amount"] = money(taxable * item["gst_percent"] / 100)
            item["line_total"] = money(taxable + item["gst_amount"])
            gst_total += item["gst_amount"]

        grand_total = money(subtotal - discount + gst_total)
        if amount_paid is None or amount_paid == "":
            paid = grand_total
        else:
            paid = money(amount_paid)
        if paid < 0:
            raise StockError("Amount paid cannot be negative.")
        outstanding = max(Decimal("0"), grand_total - paid)
        status = "paid" if outstanding == 0 else ("partial" if paid > 0 else "unpaid")

        count = conn.execute(
            "SELECT count(*) AS c FROM sales_invoices "
            "WHERE extract(year FROM created_at) = %s", (today.year,),
        ).fetchone()["c"]
        invoice_number = f"INV-{today.year}-{count + 1:05d}"

        invoice = conn.execute(
            """INSERT INTO sales_invoices
               (invoice_number, customer_name, customer_mobile, status, subtotal,
                discount, gst_total, grand_total, amount_paid, outstanding,
                payment_mode, created_by)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (invoice_number, customer_name or "Walk-in Customer", customer_mobile,
             status, subtotal, discount, gst_total, grand_total, paid, outstanding,
             payment_mode or "cash", user_id),
        ).fetchone()

        for item in prepared:
            conn.execute(
                """INSERT INTO sales_items
                   (invoice_id, medicine_id, batch_id, quantity, unit_price,
                    gst_percent, gst_amount, line_total)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (invoice["id"], item["medicine"]["id"], item["batch"]["id"],
                 item["quantity"], item["unit_price"], item["gst_percent"],
                 item["gst_amount"], item["line_total"]),
            )
            updated = conn.execute(
                """UPDATE batches SET available_quantity = available_quantity - %s
                   WHERE id = %s AND available_quantity >= %s RETURNING id""",
                (item["quantity"], item["batch"]["id"], item["quantity"]),
            ).fetchone()
            if not updated:
                raise StockError("Stock changed while billing. Please try again.")
            conn.execute(
                """INSERT INTO stock_movements
                   (medicine_id, batch_id, movement_type, quantity, reference, user_id)
                   VALUES (%s,%s,'sale',%s,%s,%s)""",
                (item["medicine"]["id"], item["batch"]["id"], -item["quantity"],
                 invoice_number, user_id),
            )
        return invoice["id"]


def record_return(user_id, invoice_id, sales_item_id, quantity, reason,
                  inspection_status):
    """Return sold units to stock (restored) or quarantine them."""
    if quantity <= 0:
        raise StockError("Return quantity must be greater than zero.")
    if not reason.strip():
        raise StockError("A return reason is required.")
    with get_conn() as conn:
        item = conn.execute(
            "SELECT * FROM sales_items WHERE id = %s AND invoice_id = %s",
            (sales_item_id, invoice_id),
        ).fetchone()
        if not item:
            raise StockError("Sale line not found.")
        already = conn.execute(
            "SELECT COALESCE(sum(quantity),0) AS q FROM returns WHERE sales_item_id = %s",
            (sales_item_id,),
        ).fetchone()["q"]
        if already + quantity > item["quantity"]:
            raise StockError(
                f"Only {item['quantity'] - already} unit(s) of this line can still be returned."
            )
        refund = money(item["line_total"] * quantity / item["quantity"])
        conn.execute(
            """INSERT INTO returns
               (invoice_id, sales_item_id, quantity, reason, inspection_status,
                refund_amount, created_by) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (invoice_id, sales_item_id, quantity, reason, inspection_status,
             refund, user_id),
        )
        if inspection_status == "quarantine":
            conn.execute(
                "UPDATE batches SET quarantined_quantity = quarantined_quantity + %s WHERE id = %s",
                (quantity, item["batch_id"]),
            )
            movement_qty = 0
        else:
            conn.execute(
                "UPDATE batches SET available_quantity = available_quantity + %s WHERE id = %s",
                (quantity, item["batch_id"]),
            )
            movement_qty = quantity
        conn.execute(
            """INSERT INTO stock_movements
               (medicine_id, batch_id, movement_type, quantity, reference, reason, user_id)
               VALUES (%s,%s,'customer_return',%s,%s,%s,%s)""",
            (item["medicine_id"], item["batch_id"], movement_qty,
             f"invoice-{invoice_id}", reason, user_id),
        )
        return refund


# ---------------------------------------------------------------------------
# Receiving stock
# ---------------------------------------------------------------------------

def receive_stock(user_id, supplier_id, medicine_id, batch_number,
                  manufacturing_date, expiry_date, quantity, purchase_price,
                  selling_price, invoice_reference="", today=None):
    """Receive one batch. Unsafe batches are recorded as rejected, never sold.

    Returns (batch_id, accepted, message).
    """
    today = today or date.today()
    cutoff = expiry_cutoff_days()
    if not batch_number.strip():
        raise StockError("Batch number is required.")
    if quantity <= 0:
        raise StockError("Quantity must be greater than zero.")
    problem = validate_intake(expiry_date, manufacturing_date, cutoff, today)

    with get_conn() as conn:
        duplicate = conn.execute(
            "SELECT id FROM batches WHERE medicine_id = %s AND batch_number = %s",
            (medicine_id, batch_number.strip()),
        ).fetchone()
        if duplicate:
            raise StockError("This batch number already exists for the medicine.")
        count = conn.execute("SELECT count(*) AS c FROM purchases").fetchone()["c"]
        purchase = conn.execute(
            """INSERT INTO purchases
               (purchase_number, supplier_id, received_date, invoice_reference,
                status, created_by)
               VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
            (f"PUR-{today.year}-{count + 1:05d}", supplier_id, today,
             invoice_reference, "rejected" if problem else "received", user_id),
        ).fetchone()
        batch = conn.execute(
            """INSERT INTO batches
               (medicine_id, purchase_id, supplier_id, batch_number,
                manufacturing_date, expiry_date, received_date, purchase_quantity,
                available_quantity, purchase_price, selling_price, status,
                rejection_reason)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (medicine_id, purchase["id"], supplier_id, batch_number.strip(),
             manufacturing_date, expiry_date, today, quantity,
             0 if problem else quantity, money(purchase_price),
             money(selling_price), "rejected" if problem else "valid",
             problem or ""),
        ).fetchone()
        if not problem:
            conn.execute(
                """INSERT INTO stock_movements
                   (medicine_id, batch_id, movement_type, quantity, reference, user_id)
                   VALUES (%s,%s,'purchase_received',%s,%s,%s)""",
                (medicine_id, batch["id"], quantity, invoice_reference, user_id),
            )
        return batch["id"], problem is None, problem or "Stock received."


# ---------------------------------------------------------------------------
# Dashboard and alerts
# ---------------------------------------------------------------------------

def expiry_alerts(today=None):
    """Expired and expiring batches that still hold stock, worst first."""
    today = today or date.today()
    rows = query_all(
        """SELECT b.*, m.name AS medicine_name, m.unit
           FROM batches b JOIN medicines m ON m.id = b.medicine_id
           WHERE b.status = 'valid' AND b.available_quantity > 0
             AND b.expiry_date <= %s + 30
           ORDER BY b.expiry_date ASC""",
        (today,),
    )
    cutoff = expiry_cutoff_days()
    for row in rows:
        row["days_remaining"] = days_remaining(row["expiry_date"], today)
        row["label"] = batch_status_label(row, cutoff, today)
        row["value_at_cost"] = money(row["available_quantity"] * row["purchase_price"])
    return rows


def low_stock():
    rows = query_all(
        """SELECT m.*, COALESCE(sum(b.available_quantity) FILTER
                  (WHERE b.status = 'valid'), 0) AS stock,
                  COALESCE(sum(b.available_quantity * b.purchase_price) FILTER
                  (WHERE b.status = 'valid'), 0) AS stock_value
           FROM medicines m LEFT JOIN batches b ON b.medicine_id = m.id
           WHERE m.is_active
           GROUP BY m.id
           HAVING COALESCE(sum(b.available_quantity) FILTER
                  (WHERE b.status = 'valid'), 0) < m.reorder_level
           ORDER BY stock ASC, m.name ASC"""
    )
    for row in rows:
        row["stock_value"] = money(row["stock_value"])
    return rows


def dashboard_stats():
    cutoff = expiry_cutoff_days()
    stats = query_one(
        """SELECT
             (SELECT count(*) FROM medicines WHERE is_active) AS medicine_count,
             (SELECT COALESCE(sum(available_quantity),0) FROM batches
               WHERE status = 'valid') AS stock_units,
             (SELECT COALESCE(sum(available_quantity * purchase_price),0)
                FROM batches WHERE status = 'valid') AS stock_value,
             (SELECT COALESCE(sum(grand_total),0) FROM sales_invoices
               WHERE created_at >= now() - interval '30 days') AS revenue_30d,
             (SELECT COALESCE(sum(quantity),0) FROM sales_items si
                JOIN sales_invoices inv ON inv.id = si.invoice_id
               WHERE inv.created_at >= now() - interval '30 days') AS sold_units_30d,
             (SELECT count(*) FROM batches WHERE status = 'valid'
                AND available_quantity > 0 AND expiry_date < CURRENT_DATE)
               AS expired_batches,
             (SELECT count(*) FROM batches WHERE status = 'valid'
                AND available_quantity > 0
                AND expiry_date BETWEEN CURRENT_DATE AND CURRENT_DATE + 30)
               AS expiring_batches"""
    )
    stats["stock_value"] = money(stats["stock_value"])
    stats["revenue_30d"] = money(stats["revenue_30d"])
    stats["cutoff_days"] = cutoff
    stats["low_stock"] = low_stock()
    stats["alerts"] = expiry_alerts()[:8]
    stats["recent_sales"] = query_all(
        "SELECT * FROM sales_invoices ORDER BY created_at DESC, id DESC LIMIT 6"
    )
    return stats


# ---------------------------------------------------------------------------
# Notifications (expiry + low stock, one severity-ranked list)
# ---------------------------------------------------------------------------

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2}


def notifications():
    """Expiry and low-stock warnings as one list, most severe first.

    Each item: type (expired / blocked / near_expiry / low_stock), severity
    (critical / high / medium), medicine link data, days left where it
    applies, quantity and the stock value at cost that is at risk.
    """
    items = []
    for alert in expiry_alerts():
        label = alert["label"]  # expired / blocked / near expiry
        kind = label.replace(" ", "_")
        severity = {"expired": "critical", "blocked": "high"}.get(kind, "medium")
        if label == "expired":
            message = (f"Batch {alert['batch_number']} expired "
                       f"{abs(alert['days_remaining'])} day(s) ago and cannot be sold.")
        elif label == "blocked":
            message = (f"Batch {alert['batch_number']} expires in "
                       f"{alert['days_remaining']} day(s), inside the safety "
                       "cutoff, so it is blocked from sale.")
        else:
            message = (f"Batch {alert['batch_number']} expires in "
                       f"{alert['days_remaining']} day(s). Sell it first (FEFO).")
        items.append({
            "type": kind,
            "severity": severity,
            "medicine_id": alert["medicine_id"],
            "medicine_name": alert["medicine_name"],
            "batch_number": alert["batch_number"],
            "expiry_date": alert["expiry_date"],
            "days_remaining": alert["days_remaining"],
            "quantity": alert["available_quantity"],
            "unit": alert["unit"],
            "value_at_risk": alert["value_at_cost"],
            "message": message,
        })
    for medicine in low_stock():
        out = medicine["stock"] == 0
        items.append({
            "type": "low_stock",
            "severity": "critical" if out else "medium",
            "medicine_id": medicine["id"],
            "medicine_name": medicine["name"],
            "batch_number": "",
            "expiry_date": None,
            "days_remaining": None,
            "quantity": medicine["stock"],
            "unit": medicine["unit"],
            "value_at_risk": medicine["stock_value"],
            "message": (
                "Out of stock. Reorder now." if out else
                f"Only {medicine['stock']} {medicine['unit']}(s) left, below "
                f"the reorder level of {medicine['reorder_level']}."
            ),
        })
    items.sort(key=lambda item: (
        SEVERITY_ORDER[item["severity"]],
        item["days_remaining"] if item["days_remaining"] is not None else 9999,
        item["medicine_name"],
    ))
    return items


# ---------------------------------------------------------------------------
# Purchases (supplier deliveries received into stock)
# ---------------------------------------------------------------------------

def purchases_list(limit=100):
    """Purchase records with supplier and the batches received against them."""
    rows = query_all(
        """SELECT p.*, s.name AS supplier_name, u.name AS created_by_name,
                  count(b.id) AS batch_count,
                  COALESCE(sum(b.purchase_quantity), 0) AS units_received,
                  COALESCE(sum(b.purchase_quantity * b.purchase_price), 0)
                    AS total_cost,
                  COALESCE(string_agg(DISTINCT m.name, ', '), '')
                    AS medicine_names
           FROM purchases p
           LEFT JOIN suppliers s ON s.id = p.supplier_id
           LEFT JOIN users u ON u.id = p.created_by
           LEFT JOIN batches b ON b.purchase_id = p.id
           LEFT JOIN medicines m ON m.id = b.medicine_id
           GROUP BY p.id, s.name, u.name
           ORDER BY p.received_date DESC, p.id DESC
           LIMIT %s""",
        (limit,),
    )
    for row in rows:
        row["total_cost"] = money(row["total_cost"])
    return rows


# ---------------------------------------------------------------------------
# Analytics (sales, stock and expiry figures for the analytics page/API)
# ---------------------------------------------------------------------------

def _with_bar_pct(rows, value_key):
    """Add bar_pct (0-100, relative to the largest row) for CSS bars."""
    largest = max((float(row[value_key]) for row in rows), default=0)
    for row in rows:
        row["bar_pct"] = round(100 * float(row[value_key]) / largest, 1) \
            if largest > 0 else 0
    return rows


def analytics():
    """KPIs plus breakdowns, all from live SQL aggregates."""
    stats = dashboard_stats()
    cutoff = stats["cutoff_days"]

    top_medicines = query_all(
        """SELECT m.id AS medicine_id, m.name AS medicine_name, m.unit,
                  sum(si.quantity) AS units_sold,
                  sum(si.line_total) AS revenue
           FROM sales_items si
           JOIN sales_invoices inv ON inv.id = si.invoice_id
           JOIN medicines m ON m.id = si.medicine_id
           WHERE inv.created_at >= now() - interval '30 days'
           GROUP BY m.id, m.name, m.unit
           ORDER BY units_sold DESC, revenue DESC
           LIMIT 8"""
    )
    for row in top_medicines:
        row["revenue"] = money(row["revenue"])
    _with_bar_pct(top_medicines, "units_sold")

    categories = query_all(
        """SELECT COALESCE(NULLIF(m.category, ''), 'Uncategorised') AS category,
                  count(DISTINCT m.id) AS medicine_count,
                  COALESCE(sum(b.available_quantity) FILTER
                           (WHERE b.status = 'valid'), 0) AS stock_units,
                  COALESCE(sum(b.available_quantity * b.purchase_price) FILTER
                           (WHERE b.status = 'valid'), 0) AS stock_value
           FROM medicines m LEFT JOIN batches b ON b.medicine_id = m.id
           WHERE m.is_active
           GROUP BY category
           ORDER BY stock_value DESC, category ASC"""
    )
    for row in categories:
        row["stock_value"] = money(row["stock_value"])
    _with_bar_pct(categories, "stock_value")

    expiry_risk = query_all(
        """SELECT
             CASE
               WHEN expiry_date < CURRENT_DATE THEN 'expired'
               WHEN expiry_date <= CURRENT_DATE + %s::int THEN 'blocked'
               WHEN expiry_date <= CURRENT_DATE + 30 THEN 'near_expiry'
               ELSE 'healthy'
             END AS bucket,
             count(*) AS batch_count,
             COALESCE(sum(available_quantity), 0) AS units,
             COALESCE(sum(available_quantity * purchase_price), 0) AS value
           FROM batches
           WHERE status = 'valid' AND available_quantity > 0
           GROUP BY bucket""",
        (cutoff,),
    )
    buckets = {row["bucket"]: row for row in expiry_risk}
    expiry_risk = []
    for bucket, label in (("expired", "Expired"),
                          ("blocked", f"Blocked (expires within {cutoff} days)"),
                          ("near_expiry", "Near expiry (within 30 days)"),
                          ("healthy", "Healthy (more than 30 days left)")):
        row = buckets.get(bucket, {"batch_count": 0, "units": 0, "value": 0})
        expiry_risk.append({
            "bucket": bucket, "label": label,
            "batch_count": row["batch_count"], "units": int(row["units"]),
            "value": money(row["value"]),
        })
    _with_bar_pct(expiry_risk, "value")

    daily_revenue = query_all(
        """SELECT created_at::date AS day, count(*) AS invoices,
                  COALESCE(sum(grand_total), 0) AS revenue
           FROM sales_invoices
           WHERE created_at >= CURRENT_DATE - interval '13 days'
           GROUP BY day ORDER BY day ASC"""
    )
    for row in daily_revenue:
        row["revenue"] = money(row["revenue"])
    _with_bar_pct(daily_revenue, "revenue")

    payment_modes = query_all(
        """SELECT payment_mode, count(*) AS invoices,
                  COALESCE(sum(grand_total), 0) AS revenue
           FROM sales_invoices
           WHERE created_at >= now() - interval '30 days'
           GROUP BY payment_mode ORDER BY revenue DESC"""
    )
    for row in payment_modes:
        row["revenue"] = money(row["revenue"])

    return {
        "stats": stats,
        "top_medicines": top_medicines,
        "categories": categories,
        "expiry_risk": expiry_risk,
        "daily_revenue": daily_revenue,
        "payment_modes": payment_modes,
        "low_stock": stats["low_stock"],
        "recent_sales": stats["recent_sales"],
    }
