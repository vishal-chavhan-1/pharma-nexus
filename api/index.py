"""Vercel serverless entry point for the Pharma Nexus demo.

Vercel routes every request here (see vercel.json); the Flask ``app``
object below is the WSGI application Vercel's Python runtime serves.

Demo database: unless DATABASE_URL is set in the Vercel project settings
(e.g. to a real PostgreSQL URL), the app uses SQLite at
``sqlite:////tmp/pharma.db`` -- /tmp is the only writable directory on
Vercel. That database is ephemeral: on each cold start the tables are
created and, if the database is empty, the demo data is seeded, so the
demo login (admin@pharmanexus.demo / Demo@12345) always works. Anything
entered in the demo may disappear when the instance is recycled; use
PostgreSQL for real data.
"""
import os
import sys
import traceback

# Make the project root importable however Vercel loads this file.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DATABASE_URL", "sqlite:////tmp/pharma.db")
os.environ.setdefault("SECRET_KEY", "pharma-nexus-demo-secret-change-me")

from pharma_nexus import create_app  # noqa: E402
from pharma_nexus.db import init_db, query_one  # noqa: E402

app = create_app({
    "DATABASE_URL": os.environ["DATABASE_URL"],
    "SECRET_KEY": os.environ.get("SECRET_KEY") or "pharma-nexus-demo-secret-change-me",
})


def _init_and_seed_if_empty():
    """Create tables on cold start; seed demo data only if empty."""
    with app.app_context():
        init_db()
        row = query_one("SELECT count(*) AS c FROM users")
        if not row or not row["c"]:
            from pharma_nexus.seed import seed
            seed()


try:
    _init_and_seed_if_empty()
except Exception:  # Keep the function up so /api/health can report it.
    traceback.print_exc()
