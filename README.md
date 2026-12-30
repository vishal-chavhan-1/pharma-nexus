# Pharma Nexus

**Live demo:** https://pharma-nexus.vishalchavhan.info · **Repository:** https://github.com/vishal-chavhan-1/pharma-nexus

Pharma Nexus is a pharmacy inventory and sales management system. It tracks
medicines and their stock batches, receives new stock from suppliers, bills
customers using **FEFO (First Expiry, First Out)** allocation, and warns
before stock expires — so a pharmacy sells the right batch first and never
sells expired or near-expiry medicine.

## What it does

- **Secure login with role-based access** — passwords are hashed, and each
  role sees only what it should:
  - `admin` — everything, including user management and settings
  - `pharmacist` — medicines, stock receiving, sales and returns
  - `sales` — billing and sales history
  - `inventory` — medicines and stock receiving
  - `viewer` — read-only
- **Dashboard** — medicine count, stock units and value, 30-day revenue and
  units sold, low-stock list, expiry alerts and recent sales.
- **Medicines** — add, edit, search (name, generic, brand, category, SKU),
  activate/deactivate, with category, manufacturer, strength, dosage form,
  prescription class, GST rate and reorder level.
- **Stock batches** — every batch keeps its own batch number, manufacturing
  and expiry dates, quantity, purchase price and selling price. Batches are
  never merged, so expiry tracking stays exact.
- **Receive stock** — record a supplier delivery as a new batch. Expired
  batches, and batches expiring inside the safety cutoff (10 days by
  default), are **rejected and recorded** instead of entering sellable stock.
- **FEFO billing** — a sale automatically takes stock from the batch that
  expires first, splitting across batches when needed. Expired and
  near-expiry (inside cutoff) batches are blocked from sale. Invoices include
  per-line GST, invoice discount shared across lines, payment mode
  (cash/UPI/card/bank transfer) and paid/partial/unpaid status.
- **Sales history and returns** — every invoice shows exactly which batches
  were sold. Returns restock or quarantine units and cannot exceed the sold
  quantity.
- **Expiry alerts** — expired, blocked, near-expiry and low-stock warnings
  with the value at risk.
- **Notifications** — every expiry and low-stock warning in one
  severity-ranked list (critical / high / medium), filterable by type, with
  days left, quantity and stock value at risk, linking to each medicine.
- **Analytics** — 30-day revenue and units sold, stock value, top medicines
  by sales, stock by category, expiry risk by value, daily revenue and
  payment-mode breakdown, low stock and recent sales.
- **Purchases** — every supplier delivery received into stock, with purchase
  number, invoice reference, medicines, batches, units, purchase value and
  received/rejected status.
- **Suppliers** — supplier list with contact details and payment terms.
- **Stock movement ledger and audit log** — every receive, sale and return is
  recorded.
- **REST API** — JSON endpoints for health, dashboard, medicines, batches,
  alerts, notifications, analytics, purchases and sales (see below).

## Tech stack

- **Python** with **Flask** (server-rendered pages)
- **PostgreSQL** for all data (accessed with psycopg, plain SQL)
- **HTML, CSS and JavaScript** for the interface (no front-end framework)
- **REST API** (JSON) alongside the web pages

## Quick start (Docker)

```bash
docker compose up --build
```

Then open http://localhost:5000 and log in with a demo account below.
The database tables and demo data are created automatically on first start.

## Quick start (manual)

You need Python 3.10+ and a PostgreSQL database.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then edit DATABASE_URL and SECRET_KEY
flask --app app init-db          # create tables
flask --app app seed             # load demo data
python app.py                   # http://localhost:5000
```

For production, serve with a WSGI server instead, for example
`gunicorn app:app`, set a strong `SECRET_KEY`, and set `COOKIE_SECURE=1`
behind HTTPS.

## Demo accounts

All demo accounts use the password `Demo@12345`:

| Email | Role |
| --- | --- |
| admin@pharmanexus.demo | admin |
| pharm@pharmanexus.demo | pharmacist |
| sales@pharmanexus.demo | sales |
| inventory@pharmanexus.demo | inventory |

Demo data includes 8 medicines, batches in every state — healthy,
near-expiry, blocked inside the cutoff, expired, low stock, and one batch
rejected at intake — plus the matching purchase records and a few demo
sales, so the dashboard, alerts, notifications, analytics and purchases
pages show something real immediately. **Change or delete the demo
accounts before real use.**

## How the expiry rules work

- The safety cutoff defaults to **10 days** (admin can change it in Settings).
- Receiving: a batch that is expired, or expires within the cutoff, is
  rejected and stored with its rejection reason and zero sellable quantity.
- Selling: only batches expiring **after** the cutoff can be allocated, and
  allocation is always earliest-expiry first (FEFO).
- Alerts list every batch expiring within 30 days, worst first, with its
  value at purchase cost.

## REST API

Log in through the web page first (the API uses the same session), then:

| Method | Endpoint | Description |
| --- | --- | --- |
| GET | `/api/health` | Health check (no login needed) |
| GET | `/api/dashboard` | Dashboard figures as JSON |
| GET | `/api/medicines?q=para` | List/search medicines with stock |
| POST | `/api/medicines` | Create a medicine (admin/pharmacist/inventory) |
| GET | `/api/medicines/<id>` | Medicine with its batches and expiry labels |
| GET | `/api/batches` | All batches, earliest expiry first |
| GET | `/api/alerts` | Expiry alerts and low-stock list |
| GET | `/api/notifications?type=expired` | Severity-ranked expiry/low-stock notifications (optional type filter) |
| GET | `/api/analytics` | KPIs, top medicines, category and expiry-risk breakdowns |
| GET | `/api/purchases` | Supplier deliveries with batches, units and purchase value |
| GET | `/api/sales` | Recent invoices |
| POST | `/api/sales` | Create a FEFO sale |
| GET | `/api/sales/<id>` | Invoice with batch-level line detail |

Create a sale:

```json
{
  "customer_name": "Demo Customer",
  "payment_mode": "upi",
  "discount": 0,
  "lines": [{"medicine_id": 1, "quantity": 10}]
}
```

## Project structure

```
app.py                     Entry point (python app.py / gunicorn app:app)
pharma_nexus/
  __init__.py              App factory, CLI commands (init-db, seed)
  db.py                    PostgreSQL connection and helpers
  schema.sql               Database schema
  auth.py                  Password hashing, roles, CSRF protection
  services.py              FEFO, expiry rules, sales, receiving, alerts
  views.py                 HTML pages
  api.py                   JSON REST API
  seed.py                  Demo roles, users, medicines and stock
  templates/               HTML templates
  static/                  CSS and JavaScript
tests/                     Pytest suite (runs against a test PostgreSQL DB)
docker-compose.yml         App + PostgreSQL for one-command startup
```

## Architecture

Thin HTTP layers (`views.py` for pages, `api.py` for JSON) call one service
layer (`services.py`) where every pharmacy rule lives — FEFO allocation,
the expiry safety cutoff, intake rejection, GST/discount maths — so the UI
and API can never disagree. Data is plain SQL via psycopg (no ORM), batches
are never merged, and every stock change lands in an append-only movement
ledger. Full explanation: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Limitations

Single-pharmacy scope (no multi-branch transfers), session-cookie auth for
both UI and API (no token/OAuth access yet), no barcode/printer
integration, and analytics computed on read — right-sized for one pharmacy,
not a chain.

## Running the tests

Tests run against a real, throwaway PostgreSQL database whose name must
contain `test`:

```bash
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://pharma:pharma_password@localhost:5432/pharma_nexus_test pytest
```

The suite covers login and role restrictions, medicine creation and search,
stock receiving, expired/near-expiry intake rejection, FEFO allocation
order, blocked-stock sales, GST/discount totals, partial payments, returns,
the dashboard/alerts API, and the notifications, analytics and purchases
pages and API (including login redirects and read-only role access).

## Licence

MIT — see [LICENSE](LICENSE).
