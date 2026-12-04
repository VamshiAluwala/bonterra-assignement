# Community Bridge: emergency assistance funding (MCP server)

A headless MCP server for tracking grant-funded assistance requests: submit, approve or reject, pay, and see what's committed, paid and available.

**Start here:** [`docs/SPECIFICATION.md`](docs/SPECIFICATION.md) for requirements and design, [`docs/TESTING.md`](docs/TESTING.md) for tests and traceability.

## Setup

Needs Python 3.14 and a running local PostgreSQL.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                  # set your Postgres password
.venv/bin/python -m cbfund.reset      # create and seed the database
.venv/bin/pytest -q                   # run the tests (uses CB_TEST_DATABASE_URL)
.venv/bin/python demo/client.py       # end-to-end demo through MCP
```

## Running the server

Each server process acts as one fixed staff member, set by `CB_STAFF_ID` (never by a tool argument):

```bash
CB_STAFF_ID=cb-case-1 .venv/bin/python main.py
```

Seeded staff: `cb-case-1` (case worker), `cb-pm-1` (program manager), `cb-fin-1` (finance), plus `hh-*` staff in a second nonprofit.

**With Claude Code:** open Claude Code in this folder. `.mcp.json` connects three servers, one per role (`cb-case-worker`, `cb-program-manager`, `cb-finance`), so a request can go create → approve → pay. Check them with `/mcp`.

**Deployed (future):** `.mcp.deployed.example.json` shows the hosted shape: one HTTP connection where each user signs in through SSO and their identity and role come from the login token. The server does not support this yet; it would need an HTTP transport, token checks, and a mapping from SSO user to the `staff` table.

## Layout

| Path | What it is |
|---|---|
| `main.py` | entry point: starts the MCP server (same as `python -m cbfund.server`) |
| `cbfund/` | server (`server.py`), business rules (`service.py`), schema and seed (`db.py`), reset command |
| `tests/` | service, concurrency and end-to-end MCP tests |
| `demo/client.py` | scripted MCP client demo |
| `docs/` | specification and testing write-up |
| `.env.example` | environment variables to copy into `.env` |
| `.mcp.json` | Claude Code config: one connection per role |
| `.mcp.deployed.example.json` | example for a hosted deployment with SSO (not implemented yet) |
| `ASSIGNMENT.md` | the original brief |
