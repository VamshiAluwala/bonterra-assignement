"""Config, connections, schema and seed data. `python -m cbfund.reset` uses this."""
import logging
import os
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("cbfund")


def setup_logging() -> None:
    # NFR-8: stdout carries MCP protocol, so logs go to stderr only.
    logging.basicConfig(stream=sys.stderr, level=os.environ.get("CB_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")


def load_env() -> None:
    """Read KEY=VALUE lines from ./.env without overriding real env vars."""
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def database_url() -> str:
    load_env()
    url = os.environ.get("CB_DATABASE_URL")
    if not url:
        raise RuntimeError("CB_DATABASE_URL is not set (put it in .env)")
    return url


def connect(url: str | None = None) -> psycopg.Connection:
    # One connection = one transaction: committed on clean exit, rolled back on error.
    return psycopg.connect(url or database_url(), row_factory=dict_row, connect_timeout=5,
                           # UTC timestamps; fail fast instead of hanging on a stuck lock or query
                           options="-c TimeZone=UTC -c lock_timeout=5000 -c statement_timeout=15000")


SCHEMA = """
DROP TABLE IF EXISTS payments, requests, funds, participants, staff, nonprofits CASCADE;

CREATE TABLE nonprofits (id TEXT PRIMARY KEY, name TEXT NOT NULL);

CREATE TABLE staff (
  id TEXT PRIMARY KEY,
  nonprofit_id TEXT NOT NULL REFERENCES nonprofits(id),
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('case_worker','program_manager','finance')),
  active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE participants (
  id TEXT PRIMARY KEY,
  nonprofit_id TEXT NOT NULL REFERENCES nonprofits(id),
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL
);

CREATE TABLE funds (
  id TEXT PRIMARY KEY,
  nonprofit_id TEXT NOT NULL REFERENCES nonprofits(id),
  name TEXT NOT NULL,
  allocation_cents BIGINT NOT NULL CHECK (allocation_cents > 0),
  committed_cents  BIGINT NOT NULL DEFAULT 0 CHECK (committed_cents >= 0),
  paid_cents       BIGINT NOT NULL DEFAULT 0 CHECK (paid_cents >= 0),
  CHECK (committed_cents + paid_cents <= allocation_cents)      -- NFR-2 backstop
);

CREATE TABLE requests (
  id TEXT PRIMARY KEY,
  nonprofit_id TEXT NOT NULL REFERENCES nonprofits(id),
  participant_id TEXT NOT NULL REFERENCES participants(id),
  fund_id TEXT NOT NULL REFERENCES funds(id),
  purpose TEXT NOT NULL CHECK (purpose IN ('rent','utilities','transportation','other')),
  note TEXT,
  amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','paid')),
  created_by TEXT NOT NULL REFERENCES staff(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_by TEXT REFERENCES staff(id),
  decided_at TIMESTAMPTZ,
  decision_reason TEXT,
  idempotency_key TEXT,
  UNIQUE (nonprofit_id, created_by, idempotency_key)
);

CREATE TABLE payments (
  id TEXT PRIMARY KEY,
  nonprofit_id TEXT NOT NULL REFERENCES nonprofits(id),
  request_id TEXT NOT NULL UNIQUE REFERENCES requests(id),     -- FR-7: at most one payment
  amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
  reference TEXT NOT NULL,
  recorded_by TEXT NOT NULL REFERENCES staff(id),
  recorded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

SEED = {
    "nonprofits": [("cb", "Community Bridge"), ("hh", "Harbor Housing Alliance")],
    "staff": [
        ("cb-case-1", "cb", "Casey Worker", "case_worker", True),
        ("cb-pm-1", "cb", "Morgan Manager", "program_manager", True),
        ("cb-fin-1", "cb", "Frankie Finance", "finance", True),
        ("cb-case-inactive", "cb", "Former Worker", "case_worker", False),
        ("hh-case-1", "hh", "Harper Case", "case_worker", True),
        ("hh-pm-1", "hh", "Hayden Manager", "program_manager", True),
        ("hh-fin-1", "hh", "Hollis Finance", "finance", True),
    ],
    "participants": [
        ("cb-p-1", "cb", "Maria", "Lopez"), ("cb-p-2", "cb", "James", "Carter"),
        ("cb-p-3", "cb", "Aisha", "Khan"), ("cb-p-4", "cb", "Tom", "Nguyen"),
        ("hh-p-1", "hh", "Elena", "Rossi"), ("hh-p-2", "hh", "Sam", "Okafor"),
        ("hh-p-3", "hh", "Lee", "Park"),
    ],
    "funds": [
        ("cb-fund-rent", "cb", "Emergency Rent Fund", 1_000_000),
        ("cb-fund-utility", "cb", "Utility Assistance Fund", 500_000),
        ("cb-fund-small", "cb", "Transportation Micro Fund", 50_000),
        ("hh-fund-general", "hh", "General Assistance Fund", 800_000),
    ],
}
COLUMNS = {
    "nonprofits": "id, name",
    "staff": "id, nonprofit_id, name, role, active",
    "participants": "id, nonprofit_id, first_name, last_name",
    "funds": "id, nonprofit_id, name, allocation_cents",
}


def ensure_database(url: str) -> None:
    """Create the target database if it does not exist (connects to `postgres`)."""
    info = psycopg.conninfo.conninfo_to_dict(url)
    name = info["dbname"]
    with psycopg.connect(psycopg.conninfo.make_conninfo(url, dbname="postgres"), autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            c.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name)))
            log.info("created database %s", name)


def reset(url: str | None = None) -> None:
    """NFR-7: drop and recreate all tables, then load synthetic seed data."""
    url = url or database_url()
    ensure_database(url)
    with connect(url) as conn:
        conn.execute(SCHEMA)
        for table, rows in SEED.items():
            cols = COLUMNS[table]
            marks = ", ".join(["%s"] * len(cols.split(",")))
            with conn.cursor() as cur:
                cur.executemany(f"INSERT INTO {table} ({cols}) VALUES ({marks})", rows)
