"""Database helpers.

Pharma Nexus stores everything in PostgreSQL. The connection string comes
from the DATABASE_URL environment variable, for example:
    postgresql://pharma:password@localhost:5432/pharma_nexus
"""
import os
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from flask import current_app


def database_url():
    url = current_app.config.get("DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and set it, "
            "or export DATABASE_URL before starting the app."
        )
    return url


@contextmanager
def get_conn():
    """Yield a PostgreSQL connection; commit on success, roll back on error."""
    conn = psycopg.connect(database_url(), row_factory=dict_row)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query_all(sql, params=()):
    with get_conn() as conn:
        return conn.execute(sql, params).fetchall()


def query_one(sql, params=()):
    with get_conn() as conn:
        return conn.execute(sql, params).fetchone()


def execute(sql, params=()):
    """Run a write statement; return the first row if it produces one."""
    with get_conn() as conn:
        cursor = conn.execute(sql, params)
        if cursor.description:
            return cursor.fetchone()
        return None


def init_db():
    """Create tables if they do not exist yet (safe to run repeatedly)."""
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with get_conn() as conn:
        conn.execute(schema)


def get_setting(key, default=None):
    row = query_one("SELECT value FROM settings WHERE key = %s", (key,))
    return row["value"] if row else default


def expiry_cutoff_days():
    """Batches expiring within this many days are blocked from sale/intake."""
    try:
        return int(get_setting("expiry_safety_cutoff_days", "10"))
    except (TypeError, ValueError):
        return 10


def audit(user_id, action, entity, entity_id="", details=""):
    try:
        execute(
            "INSERT INTO audit_logs (user_id, action, entity, entity_id, details) "
            "VALUES (%s, %s, %s, %s, %s)",
            (user_id, action, entity, str(entity_id), details),
        )
    except Exception:
        pass  # auditing must never break the main action
