# Architecture

Pharma Nexus is a server-rendered Flask application backed by PostgreSQL.
The design goal is simple: the pharmacy rules (what may be received, what
may be sold, and which batch a sale takes from) live in one place, are
enforced on the server, and are covered by tests against a real database.

## Layers

```
Browser / API client
        |
  views.py (HTML pages)      api.py (JSON REST API)
        \                    /
         services.py  — all business rules
              |
         db.py — psycopg, plain SQL, no ORM
              |
         PostgreSQL (schema.sql)
```

- **`pharma_nexus/__init__.py`** — app factory and CLI commands
  (`init-db`, `seed`). Configuration comes from environment variables.
- **`views.py` / `api.py`** — thin HTTP layers. They parse input, check the
  caller's permission, call a service function, and render/return the
  result. They contain no stock or money rules of their own, so the HTML UI
  and the REST API can never disagree about what is allowed.
- **`services.py`** — the core: FEFO allocation, expiry rules, receiving,
  sales, returns, alerts, notifications, analytics. Kept separate from the
  routes so the rules are easy to read and test.
- **`auth.py`** — password hashing (Werkzeug), session login, CSRF
  protection, and the role → permission map.
- **`db.py`** — connection handling and small query helpers. Plain SQL on
  purpose: every query is visible and explainable, with no ORM magic.
- **`seed.py`** — demo roles, users, medicines and batches in every expiry
  state, so a fresh install shows realistic data immediately.

## The expiry rules (the heart of the system)

One setting drives everything: the **safety cutoff**, 10 days by default,
changeable by an admin in Settings.

- **Receiving** (`validate_intake`): a batch that is already expired, or
  expires within the cutoff, is rejected. The rejection is still recorded
  (with reason and zero sellable quantity) so the delivery is auditable
  instead of silently disappearing.
- **Selling** (`sellable_batches` + `allocate_fefo`): only batches expiring
  *after* the cutoff can be allocated, earliest expiry first — FEFO. A sale
  splits across batches when one batch cannot cover the quantity, and every
  sales item records exactly which batch it came from.
- **Alerts** (`expiry_alerts`, `notifications`): expired, blocked
  (inside cutoff), near-expiry (within 30 days) and low-stock warnings,
  severity-ranked, with the stock value at risk.

Batch status (`expired` / `blocked` / `near expiry` / `ok` / `rejected`) is
computed from dates at read time, not stored — so it can never go stale
overnight.

## Money

All prices, GST and discounts use `Decimal` quantized to 2 places
(`money()` in services.py), never floats. Invoice discount is shared
across lines, GST is per line, and payment status
(paid / partial / unpaid) is derived from amount paid vs. invoice total.

## Role-based access

Permissions are named capabilities (`medicines.write`, `stock.receive`,
`sales.create`, `sales.return`, `suppliers.write`), mapped to roles in
`auth.py`:

| Role | Can do |
| --- | --- |
| admin | everything, including users and settings |
| pharmacist | medicines, receiving, sales, returns, suppliers |
| sales | billing only |
| inventory | medicines, receiving, suppliers |
| viewer | read-only |

Checks run on the server for both HTML and API routes; hiding a button in
the UI is never the only protection.

## Schema

12 tables (`pharma_nexus/schema.sql`): `roles`, `users`, `settings`,
`suppliers`, `medicines`, `purchases`, `batches`, `sales_invoices`,
`sales_items`, `returns`, `stock_movements`, `audit_logs`.

Key choices:

- **Batches are never merged.** Each delivery is its own row with batch
  number, manufacturing/expiry dates and prices — that is what makes FEFO
  and expiry tracking exact.
- **`sales_items` points at the batch**, not just the medicine, so any
  invoice can be traced to the physical stock that left the shelf, and
  returns restock (or quarantine) the right batch.
- **`stock_movements` is an append-only ledger** of every receive, sale and
  return; **`audit_logs`** records who did what. Current quantity is a
  convenience column; the ledger is the history.

## Deployment shapes

- **Production:** Flask + PostgreSQL (Docker Compose provided, or
  gunicorn behind HTTPS with `COOKIE_SECURE=1`).
- **Live demo:** a JavaScript port on Cloudflare Workers with reseeding
  demo state, so visitors can click around without a database. The Flask +
  PostgreSQL version in this repo is the real system.

## Testing

23 pytest tests run against a real, throwaway PostgreSQL database (the
test harness refuses to run unless the database name contains `test`).
They cover login/role restrictions, intake rejection, FEFO order,
blocked-stock sales, GST/discount totals, partial payments, returns, and
the dashboard/alerts/notifications/analytics/purchases pages and API.
CI runs the same suite on every push (`.github/workflows/test.yml`).

## Limitations / honest trade-offs

- Single-pharmacy scope: no multi-branch stock transfer or central
  warehouse.
- Session-cookie auth shared by UI and API; no token/OAuth API access yet.
- No barcode scanning or printer integration; billing is form-based.
- Analytics are computed with SQL aggregates on read — fine at pharmacy
  scale, would need rollups at chain scale.
