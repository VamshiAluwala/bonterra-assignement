import os

import pytest

from cbfund import db, service as svc

db.load_env()
TEST_URL = os.environ.get("CB_TEST_DATABASE_URL")
if not TEST_URL:
    raise RuntimeError("CB_TEST_DATABASE_URL must be set (see .env.example)")
# Everything in the test run, including spawned MCP servers, uses the test database.
os.environ["CB_DATABASE_URL"] = TEST_URL


@pytest.fixture(autouse=True)
def fresh_db():
    db.reset(TEST_URL)


def call(staff_id, fn, *args, **kwargs):
    """Run one service call in its own transaction, as the server does."""
    with db.connect(TEST_URL) as conn:
        return fn(conn, svc.resolve_staff(conn, staff_id), *args, **kwargs)


def fund(fund_id):
    with db.connect(TEST_URL) as conn:
        return conn.execute("SELECT * FROM funds WHERE id = %s", (fund_id,)).fetchone()


def balances(fund_id):
    f = fund(fund_id)
    return f["committed_cents"], f["paid_cents"], f["allocation_cents"] - f["committed_cents"] - f["paid_cents"]
