"""Business rules. Every function takes an open connection (= one transaction) and the
server-resolved caller. Raising AppError rolls the transaction back (NFR-3)."""
import re
import uuid
from decimal import Decimal

import psycopg

MAX_AMOUNT_CENTS = 2_500_000  # A4: $25,000.00 sanity cap
AMOUNT_RE = re.compile(r"^\d{1,8}(\.\d{1,2})?$")
PURPOSES = ("rent", "utilities", "transportation", "other")
STATUSES = ("pending", "approved", "rejected", "paid")

# Section 6 role matrix: the single source of truth for who may call what.
READ = {"case_worker", "program_manager", "finance"}
ROLES = {
    "whoami": READ, "list_participants": READ, "list_funds": READ, "get_request": READ,
    "list_requests": READ, "get_funding_summary": READ,
    "create_request": {"case_worker"},
    "approve_request": {"program_manager"},
    "reject_request": {"program_manager"},
    "record_payment": {"finance"},
}


class AppError(Exception):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


# ---------- money (NFR-1): integer cents inside, decimal strings at the edge ----------

def parse_amount(value) -> int:
    if not isinstance(value, str) or not AMOUNT_RE.match(value):
        raise AppError("VALIDATION_ERROR", "amount must be a string like '300.00' (max 2 decimals)",
                       field="amount")
    cents = int(Decimal(value) * 100)
    if not 0 < cents <= MAX_AMOUNT_CENTS:
        raise AppError("VALIDATION_ERROR", "amount must be > 0 and <= 25000.00", field="amount")
    return cents


def fmt(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def money(cents: int) -> dict:
    return {"amount": fmt(cents), "amount_cents": cents}


# ---------- identity & permissions (NFR-4, NFR-5, Section 6) ----------

def resolve_staff(conn: psycopg.Connection, staff_id: str | None) -> dict:
    if not staff_id:
        raise AppError("UNAUTHENTICATED", "no caller identity configured (CB_STAFF_ID)")
    row = conn.execute(
        "SELECT s.id, s.name, s.role, s.active, s.nonprofit_id, n.name AS nonprofit_name "
        "FROM staff s JOIN nonprofits n ON n.id = s.nonprofit_id WHERE s.id = %s", (staff_id,)
    ).fetchone()
    if not row or not row["active"]:
        raise AppError("UNAUTHENTICATED", "unknown or inactive staff identity")
    return row


def authorize(staff: dict, tool: str) -> None:
    if staff["role"] not in ROLES[tool]:
        raise AppError("FORBIDDEN", f"role '{staff['role']}' may not call {tool}")


# ---------- shaping ----------

REQUEST_SQL = """
SELECT r.*, p.id AS pay_id, p.reference AS pay_reference, p.recorded_by AS pay_recorded_by,
       p.recorded_at AS pay_recorded_at
FROM requests r LEFT JOIN payments p ON p.request_id = r.id
"""


def _iso(ts):
    return ts.isoformat() if ts else None


def shape_request(r: dict) -> dict:
    return {
        "id": r["id"], "participant_id": r["participant_id"], "fund_id": r["fund_id"],
        "purpose": r["purpose"], "note": r["note"], **money(r["amount_cents"]),
        "status": r["status"], "created_by": r["created_by"], "created_at": _iso(r["created_at"]),
        "decided_by": r["decided_by"], "decided_at": _iso(r["decided_at"]),
        "decision_reason": r["decision_reason"],
        "payment": None if not r["pay_id"] else {
            "id": r["pay_id"], "reference": r["pay_reference"],
            "recorded_by": r["pay_recorded_by"], "recorded_at": _iso(r["pay_recorded_at"])},
    }


def _fund_summaries(conn, np_id: str, fund_id: str | None = None) -> list[dict]:
    rows = conn.execute(
        "SELECT f.*, "
        + ", ".join(f"COUNT(r.id) FILTER (WHERE r.status = '{s}') AS n_{s}" for s in STATUSES)
        + " FROM funds f LEFT JOIN requests r ON r.fund_id = f.id "
        "WHERE f.nonprofit_id = %s AND (%s::text IS NULL OR f.id = %s) GROUP BY f.id ORDER BY f.id",
        (np_id, fund_id, fund_id),
    ).fetchall()
    return [{
        "fund_id": f["id"], "name": f["name"],
        "allocation": money(f["allocation_cents"]), "committed": money(f["committed_cents"]),
        "paid": money(f["paid_cents"]),
        "available": money(f["allocation_cents"] - f["committed_cents"] - f["paid_cents"]),
        "request_counts": {s: f[f"n_{s}"] for s in STATUSES},
    } for f in rows]


def _one_fund(conn, np_id, fund_id) -> dict:
    return _fund_summaries(conn, np_id, fund_id)[0]


def _get_request(conn, np_id: str, request_id: str) -> dict:
    row = conn.execute(REQUEST_SQL + "WHERE r.id = %s AND r.nonprofit_id = %s",
                       (request_id, np_id)).fetchone()
    if not row:  # other tenants' records are indistinguishable from missing ones
        raise AppError("NOT_FOUND", "request not found", request_id=request_id)
    return row


def _lock_request(conn, staff, request_id: str, expected: str) -> dict:
    """Row-lock the request (serializes competing transitions), then check its state."""
    row = conn.execute("SELECT * FROM requests WHERE id = %s AND nonprofit_id = %s FOR UPDATE",
                       (request_id, staff["nonprofit_id"])).fetchone()
    if not row:
        raise AppError("NOT_FOUND", "request not found", request_id=request_id)
    if row["status"] != expected:
        raise AppError("INVALID_TRANSITION",
                       f"request is '{row['status']}', expected '{expected}'",
                       request_id=request_id, current_status=row["status"])
    return row


# ---------- read tools (FR-1, FR-9, FR-10) ----------

def whoami(conn, staff) -> dict:
    authorize(staff, "whoami")
    return {k: staff[k] for k in ("id", "name", "role", "nonprofit_id", "nonprofit_name")}


def list_participants(conn, staff, query: str | None = None) -> dict:
    authorize(staff, "list_participants")
    rows = conn.execute(
        "SELECT id, first_name, last_name FROM participants WHERE nonprofit_id = %s "
        "AND (%s::text IS NULL OR first_name || ' ' || last_name ILIKE '%%' || %s || '%%') ORDER BY id",
        (staff["nonprofit_id"], query, query)).fetchall()
    return {"participants": rows}


def list_funds(conn, staff) -> dict:
    authorize(staff, "list_funds")
    return {"funds": _fund_summaries(conn, staff["nonprofit_id"])}


def get_request(conn, staff, request_id: str) -> dict:
    authorize(staff, "get_request")
    return {"request": shape_request(_get_request(conn, staff["nonprofit_id"], request_id))}


def list_requests(conn, staff, status=None, fund_id=None, participant_id=None, limit=50) -> dict:
    authorize(staff, "list_requests")
    if status is not None and status not in STATUSES:
        raise AppError("VALIDATION_ERROR", "unknown status", field="status")
    if not 1 <= limit <= 200:
        raise AppError("VALIDATION_ERROR", "limit must be 1-200", field="limit")
    rows = conn.execute(
        REQUEST_SQL + "WHERE r.nonprofit_id = %s "
        "AND (%s::text IS NULL OR r.status = %s) AND (%s::text IS NULL OR r.fund_id = %s) "
        "AND (%s::text IS NULL OR r.participant_id = %s) ORDER BY r.created_at DESC, r.id LIMIT %s",
        (staff["nonprofit_id"], status, status, fund_id, fund_id, participant_id, participant_id, limit),
    ).fetchall()
    return {"requests": [shape_request(r) for r in rows]}


def get_funding_summary(conn, staff, fund_id: str | None = None) -> dict:
    authorize(staff, "get_funding_summary")
    funds = _fund_summaries(conn, staff["nonprofit_id"], fund_id)
    if fund_id and not funds:
        raise AppError("NOT_FOUND", "fund not found", fund_id=fund_id)
    totals = {k: money(sum(f[k]["amount_cents"] for f in funds))
              for k in ("allocation", "committed", "paid", "available")}
    return {"nonprofit_id": staff["nonprofit_id"], "funds": funds, "totals": totals}


# ---------- write tools ----------

def create_request(conn, staff, participant_id: str, fund_id: str, purpose: str, amount: str,
                   note: str | None = None, idempotency_key: str | None = None) -> dict:
    """FR-2, FR-3, FR-11. No money moves on submission."""
    authorize(staff, "create_request")
    cents = parse_amount(amount)
    if purpose not in PURPOSES:
        raise AppError("VALIDATION_ERROR", f"purpose must be one of {PURPOSES}", field="purpose")
    note = note.strip() if note else None
    if purpose == "other" and not note:
        raise AppError("VALIDATION_ERROR", "note is required when purpose is 'other'", field="note")
    np_id = staff["nonprofit_id"]
    for table, id_ in (("participants", participant_id), ("funds", fund_id)):
        if not conn.execute(f"SELECT 1 FROM {table} WHERE id = %s AND nonprofit_id = %s",
                            (id_, np_id)).fetchone():
            raise AppError("NOT_FOUND", f"{table[:-1]} not found", id=id_)

    new_id = "req_" + uuid.uuid4().hex[:12]
    inserted = conn.execute(
        "INSERT INTO requests (id, nonprofit_id, participant_id, fund_id, purpose, note, amount_cents,"
        " created_by, idempotency_key) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        " ON CONFLICT (nonprofit_id, created_by, idempotency_key) DO NOTHING RETURNING id",
        (new_id, np_id, participant_id, fund_id, purpose, note, cents, staff["id"], idempotency_key),
    ).fetchone()
    if inserted:
        return {"request": shape_request(_get_request(conn, np_id, new_id)), "replayed": False}

    # Same key seen before: replay if payload identical, else conflict.
    prev = conn.execute(
        REQUEST_SQL + "WHERE r.nonprofit_id = %s AND r.created_by = %s AND r.idempotency_key = %s",
        (np_id, staff["id"], idempotency_key)).fetchone()
    if (prev["participant_id"], prev["fund_id"], prev["purpose"], prev["amount_cents"], prev["note"]) != \
            (participant_id, fund_id, purpose, cents, note):
        raise AppError("IDEMPOTENCY_CONFLICT", "idempotency_key was already used with a different payload",
                       request_id=prev["id"])
    return {"request": shape_request(prev), "replayed": True}


def approve_request(conn, staff, request_id: str, note: str | None = None) -> dict:
    """FR-4, NFR-2. Lock request, then reserve with a conditional UPDATE that cannot overspend."""
    authorize(staff, "approve_request")
    req = _lock_request(conn, staff, request_id, "pending")
    reserved = conn.execute(
        "UPDATE funds SET committed_cents = committed_cents + %(a)s "
        "WHERE id = %(f)s AND allocation_cents - committed_cents - paid_cents >= %(a)s RETURNING id",
        {"a": req["amount_cents"], "f": req["fund_id"]}).fetchone()
    if not reserved:
        f = conn.execute("SELECT allocation_cents - committed_cents - paid_cents AS av FROM funds "
                         "WHERE id = %s", (req["fund_id"],)).fetchone()
        raise AppError("INSUFFICIENT_FUNDS", "fund does not have enough available funding",
                       available=fmt(f["av"]), requested=fmt(req["amount_cents"]), fund_id=req["fund_id"])
    conn.execute("UPDATE requests SET status = 'approved', decided_by = %s, decided_at = now(), "
                 "decision_reason = %s WHERE id = %s", (staff["id"], note, request_id))
    return {"request": shape_request(_get_request(conn, staff["nonprofit_id"], request_id)),
            "fund": _one_fund(conn, staff["nonprofit_id"], req["fund_id"])}


def reject_request(conn, staff, request_id: str, reason: str) -> dict:
    """FR-5. Funding unchanged."""
    authorize(staff, "reject_request")
    if not reason or not reason.strip():
        raise AppError("VALIDATION_ERROR", "reason is required", field="reason")
    _lock_request(conn, staff, request_id, "pending")
    conn.execute("UPDATE requests SET status = 'rejected', decided_by = %s, decided_at = now(), "
                 "decision_reason = %s WHERE id = %s", (staff["id"], reason.strip(), request_id))
    return {"request": shape_request(_get_request(conn, staff["nonprofit_id"], request_id))}


def record_payment(conn, staff, request_id: str) -> dict:
    """FR-6, FR-7. Move committed -> paid; available unchanged. UNIQUE(request_id) backstops retries."""
    authorize(staff, "record_payment")
    req = _lock_request(conn, staff, request_id, "approved")
    conn.execute("UPDATE funds SET committed_cents = committed_cents - %(a)s, "
                 "paid_cents = paid_cents + %(a)s WHERE id = %(f)s",
                 {"a": req["amount_cents"], "f": req["fund_id"]})
    pay_id = "pay_" + uuid.uuid4().hex[:12]
    conn.execute("INSERT INTO payments (id, nonprofit_id, request_id, amount_cents, reference, recorded_by)"
                 " VALUES (%s,%s,%s,%s,%s,%s)",
                 (pay_id, staff["nonprofit_id"], request_id, req["amount_cents"], f"SIM-{pay_id}", staff["id"]))
    conn.execute("UPDATE requests SET status = 'paid' WHERE id = %s", (request_id,))
    return {"request": shape_request(_get_request(conn, staff["nonprofit_id"], request_id)),
            "fund": _one_fund(conn, staff["nonprofit_id"], req["fund_id"])}
