"""End-to-end through real MCP stdio (AC-16, AC-18, AC-19, AC-20, plus AC-13 at the protocol level)."""
import json
import sys
from pathlib import Path

import anyio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "demo"))
from client import run_demo, session_as  # noqa: E402

EXPECTED_TOOLS = {"whoami", "list_participants", "list_funds", "create_request", "approve_request",
                  "reject_request", "record_payment", "get_request", "list_requests", "get_funding_summary"}


def error_of(res):
    assert res.isError, res
    return json.loads(res.content[0].text)


def test_demo_flow_end_to_end():  # AC-20, AC-19 (clean protocol = parse succeeded)
    result = anyio.run(run_demo, False)
    assert set(result["tools"]) == EXPECTED_TOOLS
    fund = result["summary"]["funds"][0]
    assert (fund["committed"]["amount"], fund["paid"]["amount"], fund["available"]["amount"]) == \
        ("0.00", "300.00", "9700.00")


def test_tools_have_schemas_and_no_edit_tool():  # NFR-9, AC-18
    async def go():
        async with session_as("cb-case-1") as s:
            return (await s.list_tools()).tools
    tools = anyio.run(go)
    assert all(t.inputSchema and t.outputSchema for t in tools)
    assert not any(name.startswith(("update", "edit")) for name in (t.name for t in tools))
    props = {t.name: t.inputSchema.get("properties", {}) for t in tools}
    assert not any(k in p for p in props.values() for k in ("staff_id", "role", "nonprofit_id"))


def test_protocol_errors():  # AC-13, AC-14, AC-16, AC-11 over MCP
    async def go():
        async with session_as(None) as s:
            assert error_of(await s.call_tool("whoami", {}))["code"] == "UNAUTHENTICATED"
        async with session_as("nobody") as s:
            assert error_of(await s.call_tool("list_funds", {}))["code"] == "UNAUTHENTICATED"
        async with session_as("cb-case-1") as s:
            base = {"participant_id": "cb-p-1", "fund_id": "cb-fund-rent", "purpose": "rent"}
            e = error_of(await s.call_tool("create_request", {**base, "amount": "10.00", "role": "program_manager"}))
            assert e["code"] == "VALIDATION_ERROR"
            e = error_of(await s.call_tool("create_request", {**base, "amount": 300}))
            assert e["code"] == "VALIDATION_ERROR"
            e = error_of(await s.call_tool("create_request", {**base, "amount": "10.001"}))
            assert e["code"] == "VALIDATION_ERROR"
            ok = await s.call_tool("create_request", {**base, "amount": "10.00"})
            rid = ok.structuredContent["request"]["id"]
            assert error_of(await s.call_tool("approve_request", {"request_id": rid}))["code"] == "FORBIDDEN"
        async with session_as("hh-pm-1") as s:
            assert error_of(await s.call_tool("approve_request", {"request_id": rid}))["code"] == "NOT_FOUND"
    anyio.run(go)


def test_server_tells_client_its_role():  # client can route each step without the user naming a role
    async def go():
        out = {}
        for sid in ("cb-case-1", "cb-pm-1", "cb-fin-1", None):
            async with session_as(sid) as s:
                out[sid] = s.init_result.instructions
        return out
    ins = anyio.run(go)
    assert "role case_worker" in ins["cb-case-1"] and "Write actions allowed here: create_request" in ins["cb-case-1"]
    assert "role program_manager" in ins["cb-pm-1"] and "approve_request, reject_request" in ins["cb-pm-1"]
    assert "role finance" in ins["cb-fin-1"] and "record_payment" in ins["cb-fin-1"]
    assert "no identity configured" in ins[None]
    assert all("case_worker      create_request" in v for v in ins.values())  # shared workflow
