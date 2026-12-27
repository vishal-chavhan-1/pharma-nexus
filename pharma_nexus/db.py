"""Database helpers.

Pharma Nexus stores everything in PostgreSQL by default. The connection
string comes from the DATABASE_URL environment variable, for example:
    postgresql://pharma:password@localhost:5432/pharma_nexus

Demo fallback: if DATABASE_URL starts with ``sqlite://`` or the environment
variable ``DEMO_SQLITE=1`` is set, the same PostgreSQL-flavoured SQL used
throughout the app is translated on the fly and run against SQLite
(standard-library ``sqlite3``). This is what the Vercel demo deployment
uses, with the database file in ``/tmp`` (the only writable directory on
Vercel's serverless filesystem). Demo data there is ephemeral: it is
re-seeded on cold start and lost when the instance is recycled. Real
deployments should keep using PostgreSQL.

Examples:
    DATABASE_URL=sqlite:////tmp/pharma.db   (absolute path, four slashes)
    DATABASE_URL=sqlite:///pharma.db        (relative to the working dir)
    DEMO_SQLITE=1                           (defaults to /tmp/pharma.db)
"""
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from flask import current_app, has_app_context

try:  # Only needed for the PostgreSQL path; the SQLite demo must work
    import psycopg  # even where psycopg is not installed.
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None

DEFAULT_SQLITE_URL = "sqlite:////tmp/pharma.db"


def database_url():
    url = None
    if has_app_context():
        url = current_app.config.get("DATABASE_URL")
    url = url or os.environ.get("DATABASE_URL")
    if os.environ.get("DEMO_SQLITE") == "1" and not (
        url and url.startswith("sqlite://")
    ):
        return DEFAULT_SQLITE_URL
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and set it, "
            "or export DATABASE_URL before starting the app. For the demo, "
            "set DEMO_SQLITE=1 or DATABASE_URL=sqlite:////tmp/pharma.db."
        )
    return url


def is_sqlite(url=None):
    if os.environ.get("DEMO_SQLITE") == "1":
        return True
    url = url if url is not None else database_url()
    return bool(url) and url.startswith("sqlite://")


def _sqlite_path(url):
    """sqlite:////tmp/pharma.db -> /tmp/pharma.db; sqlite:///x.db -> x.db."""
    rest = url[len("sqlite://"):]
    if rest.startswith("/"):
        rest = rest[1:]
    return rest or ":memory:"


# ---------------------------------------------------------------------------
# PostgreSQL -> SQLite SQL translation (demo fallback only)
# ---------------------------------------------------------------------------

def translate_sql(sql):
    """Translate the PostgreSQL dialect used by this app into SQLite SQL.

    Covers every construct the codebase actually uses: %s placeholders,
    ILIKE, ::casts, extract(year FROM ...), now(), intervals,
    CURRENT_DATE +/- N, date-param + N / + %s::int, FOR UPDATE and
    string_agg. SQLite natively supports RETURNING, ON CONFLICT ...
    excluded.col and aggregate FILTER (WHERE ...), so those pass through.
    """
    # extract(year FROM created_at) -> CAST(strftime('%Y', created_at) AS INTEGER)
    fmt = {"year": "%Y", "month": "%m", "day": "%d",
           "hour": "%H", "minute": "%M", "second": "%S"}
    sql = re.sub(
        r"extract\(\s*(\w+)\s+FROM\s+([^)]+?)\)",
        lambda m: "CAST(strftime('{}', {}) AS INTEGER)".format(
            fmt.get(m.group(1).lower(), "%Y"), m.group(2).strip()),
        sql, flags=re.IGNORECASE,
    )
    # created_at::date -> date(created_at)  (before generic cast removal)
    sql = re.sub(r"(\b\w+(?:\.\w+)?)::date\b", r"date(\1)", sql,
                 flags=re.IGNORECASE)
    # now() - interval '30 days' -> datetime('now', '-30 days')
    sql = re.sub(
        r"\bnow\(\)\s*([+-])\s*interval\s*'(\d+)\s+days?'",
        r"datetime('now', '\1\2 days')", sql, flags=re.IGNORECASE)
    # CURRENT_DATE - interval '13 days' -> date('now', '-13 days')
    sql = re.sub(
        r"\bCURRENT_DATE\s*([+-])\s*interval\s*'(\d+)\s+days?'",
        r"date('now', '\1\2 days')", sql, flags=re.IGNORECASE)
    # CURRENT_DATE + %s::int -> date('now', '+' || %s || ' days')
    sql = re.sub(
        r"\bCURRENT_DATE\s*([+-])\s*%s(?:::int(?:eger)?)?\b",
        r"date('now', '\1' || %s || ' days')", sql, flags=re.IGNORECASE)
    # CURRENT_DATE + 30 / CURRENT_DATE - 30 -> date('now', '+30 days')
    sql = re.sub(
        r"\bCURRENT_DATE\s*([+-])\s*(\d+)\b",
        r"date('now', '\1\2 days')", sql, flags=re.IGNORECASE)
    # date-param + %s::int -> date(%s, '+' || %s || ' days')
    sql = re.sub(
        r"%s\s*([+-])\s*%s(?:::int(?:eger)?)?\b",
        r"date(%s, '\1' || %s || ' days')", sql, flags=re.IGNORECASE)
    # date-param + 30 (e.g. expiry_date <= %s + 30) -> date(%s, '+30 days')
    sql = re.sub(
        r"%s\s*([+-])\s*(\d+)\b",
        r"date(%s, '\1\2 days')", sql, flags=re.IGNORECASE)
    # Remaining casts: %s::int, x::text, ... -> drop the cast
    sql = re.sub(r"::\w+(?:\(\d+(?:,\s*\d+)?\))?", "", sql)
    # string_agg(DISTINCT m.name, ', ') -> group_concat(DISTINCT m.name)
    # (SQLite allows DISTINCT only with a single argument; the default
    # separator is ',' instead of ', '.)
    sql = re.sub(r"string_agg\(\s*DISTINCT\s+([^,)]+?)\s*,\s*'[^']*'\s*\)",
                 r"group_concat(DISTINCT \1)", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bstring_agg\(", "group_concat(", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bILIKE\b", "LIKE", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bnow\(\)", "CURRENT_TIMESTAMP", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bFOR\s+UPDATE\b", "", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bEXCLUDED\.", "excluded.", sql, flags=re.IGNORECASE)
    # Placeholders last, so the %Y etc. introduced above is untouched.
    sql = sql.replace("%s", "?")
    return sql


def translate_schema(schema):
    """Translate schema.sql (PostgreSQL DDL) into SQLite DDL."""
    sql = re.sub(r"\bSERIAL\s+PRIMARY\s+KEY\b",
                 "INTEGER PRIMARY KEY AUTOINCREMENT", schema,
                 flags=re.IGNORECASE)
    sql = re.sub(r"\bBOOLEAN\b", "INTEGER", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bDEFAULT\s+TRUE\b", "DEFAULT 1", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bDEFAULT\s+FALSE\b", "DEFAULT 0", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bTIMESTAMPTZ\b", "TEXT", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bTIMESTAMP\b", "TEXT", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bnow\(\)", "CURRENT_TIMESTAMP", sql, flags=re.IGNORECASE)
    return sql


# ---------------------------------------------------------------------------
# SQLite parameter / result adaptation
#
# PostgreSQL (via psycopg) returns date/datetime/Decimal/bool objects and
# accepts them as parameters. SQLite stores ISO text / REAL / 0-1, so adapt
# in both directions to keep the rest of the app dialect-agnostic
# (templates call .strftime(), services do date arithmetic and money()).
# ---------------------------------------------------------------------------

_DATE_COLUMNS = {"expiry_date", "manufacturing_date", "received_date", "day"}
_DATETIME_COLUMNS = {"created_at", "updated_at", "last_login_at"}
_DECIMAL_COLUMNS = {
    "gst_percent", "purchase_price", "selling_price", "subtotal", "discount",
    "gst_total", "grand_total", "amount_paid", "outstanding", "unit_price",
    "gst_amount", "line_total", "refund_amount", "stock_value",
    "revenue_30d", "total_cost", "revenue", "value",
}
_BOOL_COLUMNS = {"is_active"}


def _adapt_param(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def _adapt_value(column, value):
    if value is None:
        return None
    if column in _BOOL_COLUMNS:
        return bool(value)
    if column in _DATE_COLUMNS and isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return value
    if column in _DATETIME_COLUMNS and isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if column in _DECIMAL_COLUMNS and isinstance(value, (int, float, str)):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    return value


class _SQLiteCursor:
    """Mimics the psycopg cursor surface the app uses (dict rows)."""

    def __init__(self, cursor):
        self._cursor = cursor

    @property
    def description(self):
        return self._cursor.description

    @property
    def rowcount(self):
        return self._cursor.rowcount

    @property
    def lastrowid(self):
        return self._cursor.lastrowid

    def _to_dict(self, row):
        if row is None:
            return None
        columns = [col[0] for col in self._cursor.description]
        return {col: _adapt_value(col, val) for col, val in zip(columns, row)}

    def fetchone(self):
        return self._to_dict(self._cursor.fetchone())

    def fetchall(self):
        return [self._to_dict(row) for row in self._cursor.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class _SQLiteConnection:
    """Mimics psycopg's connection.execute() returning a cursor."""

    def __init__(self, url):
        path = _sqlite_path(url)
        if path != ":memory:":
            Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, timeout=30)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")

    def execute(self, sql, params=()):
        cursor = self._conn.execute(
            translate_sql(sql), tuple(_adapt_param(p) for p in (params or ()))
        )
        return _SQLiteCursor(cursor)

    def executescript(self, script):
        return self._conn.executescript(script)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


# ---------------------------------------------------------------------------
# Connection handling (PostgreSQL by default, SQLite for the demo)
# ---------------------------------------------------------------------------

@contextmanager
def get_conn():
    """Yield a connection; commit on success, roll back on error."""
    url = database_url()
    if is_sqlite(url):
        conn = _SQLiteConnection(url)
    else:
        if psycopg is None:  # pragma: no cover
            raise RuntimeError(
                "psycopg is not installed, so PostgreSQL cannot be used. "
                "Install requirements.txt or set DEMO_SQLITE=1 for the demo."
            )
        conn = psycopg.connect(url, row_factory=dict_row)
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
        if is_sqlite():
            conn.executescript(translate_schema(schema))
        else:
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
