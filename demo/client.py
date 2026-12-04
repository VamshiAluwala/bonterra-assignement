"""Reproducible MCP client demo (no LLM). Launches the stdio server once per fixture identity:

  case worker creates -> program manager approves -> finance pays -> funding summary.

Run:  .venv/bin/python -m cbfund.reset && .venv/bin/python demo/client.py
"""
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent


@asynccontextmanager
async def session_as(staff_id: str | None):
    env = {k: v for k, v in os.environ.items() if k != "CB_STAFF_ID"}
    if staff_id:
        env["CB_STAFF_ID"] = staff_id  # trusted launcher config: the only way identity is set
    params = StdioServerParameters(command=sys.executable, args=["-m", "cbfund.server"], env=env, cwd=str(ROOT))
    with open(os.devnull, "w") as devnull:  # server logs (stderr) kept out of the demo output
        async with stdio_client(params, errlog=devnull) as (read, write):
            async with ClientSession(read, write) as session:
                session.init_result = await session.initialize()  # carries server instructions
                yield session


async def call(session, tool, **args):
    res = await session.call_tool(tool, args)
    if res.isError:
        raise RuntimeError(f"{tool} failed: {res.content[0].text}")
    return res.structuredContent


def show(title, data):
    print(f"\n=== {title}\n{json.dumps(data, indent=2)}")


async def run_demo(verbose=True) -> dict:
    out = show if verbose else (lambda *_: None)

    async with session_as("cb-case-1") as s:
        tools = await s.list_tools()
        out("Discovered tools", [t.name for t in tools.tools])
        req = (await call(s, "create_request", participant_id="cb-p-1", fund_id="cb-fund-rent",
                          purpose="rent", amount="300.00", note="December rent"))["request"]
        out("Case worker created request", {k: req[k] for k in ("id", "status", "amount")})

    async with session_as("cb-pm-1") as s:
        res = await call(s, "approve_request", request_id=req["id"])
        out("Program manager approved", {"status": res["request"]["status"], "fund": res["fund"]})

    async with session_as("cb-fin-1") as s:
        res = await call(s, "record_payment", request_id=req["id"])
        out("Finance recorded payment", {"status": res["request"]["status"], "payment": res["request"]["payment"]})
        summary = await call(s, "get_funding_summary", fund_id="cb-fund-rent")
        out("Final funding summary", summary)

    return {"request_id": req["id"], "summary": summary, "tools": [t.name for t in tools.tools]}


if __name__ == "__main__":
    asyncio.run(run_demo())
