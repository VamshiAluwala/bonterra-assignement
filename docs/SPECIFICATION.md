# Emergency Assistance Funding: Specification

**Status:** v0.7. v0.1 was the initial draft, written before implementation (2026-12-03); later versions are listed in Section 12.
**Change log:** see Section 12. Every significant change after this version gets an entry there with its reason.

---

## 1. Overview

Community Bridge and other nonprofits give participants grant money for essential expenses. This system is a **headless MCP server**. Staff use it through MCP clients (AI assistants or scripts) to submit, approve, reject and pay assistance requests against fixed grant funds, and to see how much of each fund is committed, paid and available.

**Stack (decided):** Python 3.14, **FastMCP** from the official `mcp` Python SDK, pinned to `mcp==1.30.0` (stdio transport), **PostgreSQL** (the local server) through `psycopg` 3, Pydantic v2 for schemas, pytest. Dependencies are pinned in `requirements.txt` and installed into a `.venv`.

## 2. Requirements

### 2.1 Users

| Role | Code | Summary |
|---|---|---|
| Case worker | `case_worker` | Submits requests for existing participants |
| Program manager | `program_manager` | Approves or rejects pending requests |
| Finance staff | `finance` | Records simulated payments on approved requests |

Each staff member belongs to exactly one nonprofit and has exactly one role.

### 2.2 Functional requirements

| ID | Requirement |
|---|---|
| FR-1 | Any staff role can look up participants and funds in their own nonprofit. |
| FR-2 | A case worker can submit a request with participant, fund, purpose, amount and an optional note. New requests are `pending`. |
| FR-3 | Submitting a request does not change any fund balance. |
| FR-4 | A program manager can approve a `pending` request. Approval reserves the full amount (committed += amount), and only if the fund has enough available. |
| FR-5 | A program manager can reject a `pending` request with a reason. Fund balances do not change. |
| FR-6 | Finance staff can record a payment on an `approved` request, for the full amount only. The amount moves from committed to paid, and available does not change. |
| FR-7 | A request can be paid at most once. |
| FR-8 | Requests cannot be edited after submission. Only the status transitions in Section 3.1 change a request. |
| FR-9 | Any staff role can get one request, or list requests filtered by status, fund or participant. |
| FR-10 | Any staff role can get funding summaries (allocation, committed, paid, available) per fund, plus totals for the nonprofit. |
| FR-11 | `create_request` accepts an optional idempotency key, so a retried submission does not create a duplicate request. |

### 2.3 Non-functional and security requirements

| ID | Requirement |
|---|---|
| NFR-1 | Money uses exact cent arithmetic in USD. No floating point anywhere. |
| NFR-2 | Approval and its reservation happen in one atomic transaction, so competing approvals cannot overspend a fund. |
| NFR-3 | A failed action (invalid, unauthorized, conflicting) leaves business state unchanged. |
| NFR-4 | The server resolves caller identity from trusted configuration. A missing or unknown identity is rejected. |
| NFR-5 | Staff can only read or change records belonging to their own nonprofit. |
| NFR-6 | Tool arguments, prompts and stored text never grant permissions. |
| NFR-7 | Storage is persistent and local. A setup/reset command, separate from server startup, rebuilds it with seed data. |
| NFR-8 | Logs go to stderr or a file, never to stdout, because stdout carries the MCP protocol. |
| NFR-9 | Every tool has a validated input schema, a declared output schema and structured results. |

### 2.4 Goals and non-goals

**Goals:** a correct ledger, enforced permissions, a server that is easy to drive from any MCP client, and tests that prove the invariants hold.

**Non-goals:** a UI, real payments, OAuth implementation, remote hosting, MCP resources and prompts, participant intake, grant applications, partial payments, cancellations, refunds, payment failures, multiple currencies, and editing participants, funds or staff through MCP (seed data only).

### 2.5 Assumptions (see also Section 11)

- A1. Funds have no start or end dates, and allocations never change at runtime.
- A2. A request draws on exactly one fund, and that fund must belong to the same nonprofit as the participant.
- A3. Purpose is one of: `rent`, `utilities`, `transportation`, `other`.
- A4. Maximum amount per request is $25,000.00. This is a sanity limit, not business policy.
- A5. Because each action belongs to a different role, no single person can create, approve and pay the same request. No extra separation-of-duties rule is needed.
- A6. One server process serves one identity, chosen at launch. That mirrors stdio, where each client runs its own server process.

## 3. Business behavior

### 3.1 Request states

```mermaid
%% diagram: request-lifecycle
stateDiagram-v2
  direction LR
  [*] --> Pending: case worker submits
  Pending --> Approved: program manager approves, amount reserved
  Pending --> Rejected: program manager rejects, no money moves
  Approved --> Paid: finance records payment, reserved becomes paid
  Rejected --> [*]
  Paid --> [*]
```

| From | To | Action | Fund effect |
|---|---|---|---|
| (new) | pending | `create_request` | none |
| pending | approved | `approve_request` | committed += amount (requires available >= amount) |
| pending | rejected | `reject_request` | none |
| approved | paid | `record_payment` | committed -= amount, paid += amount |

`rejected` and `paid` are terminal. Any other transition fails with `INVALID_TRANSITION`.

### 3.2 Budget calculations

All values are integer cents.

```
available = allocation - committed - paid
```

Invariants, enforced by DB `CHECK` constraints as well as application code:
- `committed >= 0`, `paid >= 0`, `committed + paid <= allocation`
- `committed` = sum of amounts of the fund's `approved` requests
- `paid` = sum of amounts of the fund's `paid` requests

Worked example: fund allocation $10,000.00.
1. Create a $300.00 request: 0 committed / 0 paid / 10,000.00 available.
2. Approve it: 300.00 committed / 0 paid / 9,700.00 available.
3. Pay it: 0 committed / 300.00 paid / 9,700.00 available.

### 3.3 Validation

| Field | Rule |
|---|---|
| `amount` | A JSON **string** matching `^\d{1,8}(\.\d{1,2})?$`, value > 0 and <= 25000.00. Parsed with `Decimal` and converted to integer cents. Numbers, negatives, zero, or more than 2 decimals give `VALIDATION_ERROR`. |
| `purpose` | Enum (A3). |
| `note` | Optional, <= 500 chars. Required when `purpose = other`. |
| `reason` (reject) | Required, 1 to 500 chars. |
| IDs | Non-empty strings <= 64 chars. Unknown IDs, or IDs from another nonprofit, give `NOT_FOUND`. |
| `idempotency_key` | Optional, 1 to 100 chars. |

Amounts are strings because a JSON float like `0.1 + 0.2` cannot hold cents exactly. Outputs return both `amount` (string `"300.00"`) and `amount_cents` (int).

### 3.4 Retry and idempotency behavior

| Situation | Result | State change |
|---|---|---|
| `approve_request` on an already approved or paid request | `INVALID_TRANSITION`, details include `current_status` | none |
| `reject_request` on a non-pending request | `INVALID_TRANSITION` | none |
| `record_payment` on an already paid request | `INVALID_TRANSITION`, details include `current_status: "paid"` | none |
| `create_request` retried with the same `idempotency_key` and identical payload | Success, returns the **original** request (`replayed: true`) | none |
| Same key, different payload | `IDEMPOTENCY_CONFLICT` | none |
| `create_request` without a key | Always creates a new request | new request |

Transitions are not silently idempotent. A retry gets an explicit error that includes the current status, so the client can tell the earlier call succeeded. Financial effects happen exactly once, guarded in three places: the status check inside the transaction, the conditional `UPDATE ... WHERE status = ?`, and `UNIQUE(payments.request_id)`.

### 3.5 Check order for every mutating tool

1. Validate input schema at the MCP layer (types, enums, lengths, unknown args) -> `VALIDATION_ERROR`
2. Resolve identity -> `UNAUTHENTICATED`
3. Check role -> `FORBIDDEN`, then business validation (amount format and range, note rules) -> `VALIDATION_ERROR`
4. Load the target, scoped to the caller's nonprofit -> `NOT_FOUND`
5. Check state -> `INVALID_TRANSITION`
6. Check funds -> `INSUFFICIENT_FUNDS`
7. Commit

Steps 4 to 7 run inside one transaction. The request row is locked with `SELECT ... FOR UPDATE` and the fund row is changed with a conditional `UPDATE`. Any error rolls the transaction back.

## 4. Data model

PostgreSQL, database `cbfund` (tests use `cbfund_test`). Every business table carries `nonprofit_id`, and every query filters on the caller's `nonprofit_id`.

```
nonprofits    (id PK, name)
staff         (id PK, nonprofit_id FK, name, role CHECK IN (case_worker, program_manager, finance), active BOOL)
participants  (id PK, nonprofit_id FK, first_name, last_name)
funds         (id PK, nonprofit_id FK, name,
               allocation_cents INT CHECK > 0,
               committed_cents  INT NOT NULL DEFAULT 0 CHECK >= 0,
               paid_cents       INT NOT NULL DEFAULT 0 CHECK >= 0,
               CHECK (committed_cents + paid_cents <= allocation_cents))
requests      (id PK, nonprofit_id FK, participant_id FK, fund_id FK,
               purpose, note, amount_cents INT CHECK > 0,
               status CHECK IN (pending, approved, rejected, paid),
               created_by FK staff, created_at,
               decided_by FK staff NULL, decided_at NULL, decision_reason NULL,
               idempotency_key NULL,
               UNIQUE (nonprofit_id, created_by, idempotency_key))
payments      (id PK, nonprofit_id FK, request_id FK UNIQUE, amount_cents INT,
               reference, recorded_by FK staff, recorded_at)
```

- **Ownership:** a request, its participant and its fund must all share one `nonprofit_id`. This is checked on create.
- **IDs:** prefixed random strings (`req_...`, `pay_...`) for created rows, readable IDs (`cb-fund-rent`) for seed rows.
- **Timestamps:** UTC ISO-8601.
- **Money:** `BIGINT` cents in storage, `Decimal` only at the input/output boundary. Fund balances are kept as stored counters, updated in the same transaction as the request status, so the overspend check is a single conditional `UPDATE`. A test checks the counters against the sums from Section 3.2.
- **Payment reference:** simulated, generated as `SIM-<pay_id>`.

## 5. MCP interface

Server name `community-bridge-funding`, stdio transport. Every tool declares an output schema and returns `structuredContent`.

**Error results** set `isError: true`, with JSON text content `{"code": ..., "message": ..., "details": {...}}`.
Codes: `UNAUTHENTICATED`, `FORBIDDEN`, `NOT_FOUND`, `VALIDATION_ERROR`, `INVALID_TRANSITION`, `INSUFFICIENT_FUNDS`, `IDEMPOTENCY_CONFLICT`, `INTERNAL`.

**Shared output shapes:**

```jsonc
Money   = { "amount": "300.00", "amount_cents": 30000 }
Request = { "id", "participant_id", "fund_id", "purpose", "note",
            "amount", "amount_cents", "status",
            "created_by", "created_at", "decided_by", "decided_at", "decision_reason",
            "payment": null | { "id", "reference", "recorded_by", "recorded_at" } }
FundSummary = { "fund_id", "name", "allocation", "committed", "paid", "available",   // Money each
                "request_counts": { "pending", "approved", "rejected", "paid" } }
```

| Tool | Roles | Input | Output | Side effects | Notable errors |
|---|---|---|---|---|---|
| `whoami` | all | none | `{staff_id, name, role, nonprofit_id, nonprofit_name}` | none | `UNAUTHENTICATED` |
| `list_participants` | all | `{query?: str}` (case-insensitive name match) | `{participants: [{id, first_name, last_name}]}` | none | none |
| `list_funds` | all | none | `{funds: [FundSummary]}` | none | none |
| `create_request` | case_worker | `{participant_id, fund_id, purpose, amount, note?, idempotency_key?}` | `{request: Request, replayed: bool}` | inserts a pending request | `FORBIDDEN`, `NOT_FOUND`, `VALIDATION_ERROR`, `IDEMPOTENCY_CONFLICT` |
| `approve_request` | program_manager | `{request_id, note?}` | `{request: Request, fund: FundSummary}` | status -> approved, fund committed += amount | `INVALID_TRANSITION`, `INSUFFICIENT_FUNDS` (details: `available`, `requested`) |
| `reject_request` | program_manager | `{request_id, reason}` | `{request: Request}` | status -> rejected | `INVALID_TRANSITION` |
| `record_payment` | finance | `{request_id}` | `{request: Request, fund: FundSummary}` | inserts payment, status -> paid, committed -= amount, paid += amount | `INVALID_TRANSITION` |
| `get_request` | all | `{request_id}` | `{request: Request}` | none | `NOT_FOUND` |
| `list_requests` | all | `{status?, fund_id?, participant_id?, limit?: 1 to 200, default 50}` | `{requests: [Request]}` (newest first) | none | `VALIDATION_ERROR` |
| `get_funding_summary` | all | `{fund_id?}` | `{nonprofit_id, funds: [FundSummary], totals: {allocation, committed, paid, available}}` | none | `NOT_FOUND` |

**Server instructions (sent at `initialize`).** They describe the domain, the 3-step workflow with the role that owns each step, the money formula, how to resolve names to IDs, the amount format and the error codes. At startup the server appends who this connection is, for example: *"THIS CONNECTION acts as Morgan Manager (cb-pm-1), role program_manager at Community Bridge. Write actions allowed here: approve_request, reject_request."* When several connections are configured (one per role), the client can then pick the right one for each step without the user naming a role. The instructions only inform the client. Enforcement stays on the server (Section 6).

**Tool descriptions** follow one pattern: what it does and which workflow step, *Who can call*, *Requires* (status), *Effect* on money, *Next step*, *Errors*. Parameter descriptions say where an ID comes from (e.g. `fund_id` from `list_funds`).

## 6. Permissions

### 6.1 In this exercise (fixture identities)

- **Identity source:** the env var `CB_STAFF_ID`, set by whoever launches the server (the MCP client config or the demo script). The server reads it at startup and **looks it up in the `staff` table on every tool call**, so deactivating someone takes effect at once. Role and nonprofit always come from that row.
- **Missing, unknown or inactive identity:** the server still starts, so the client can connect and see the error, but every tool returns `UNAUTHENTICATED`.
- **No argument can carry identity or tenant.** No tool takes `staff_id`, `role` or `nonprofit_id`. `StrictFastMCP` rejects unknown arguments, so `role: "program_manager"` slipped into a call fails with `VALIDATION_ERROR`. Notes, purposes and names are stored and returned as data, never interpreted.
- **Role matrix:** one dict, `service.ROLES = {tool: allowed_roles}`. `authorize()` checks it at the top of every service function. The whole permission model fits in about ten lines.
- **Tenant boundary:** every query includes `WHERE nonprofit_id = <caller's nonprofit>`. A record from another nonprofit can't be told apart from one that doesn't exist (`NOT_FOUND`).
- **Telling the client:** at `initialize` the server sends instructions naming this connection's staff member, role and allowed write actions (Section 5). This guides the client. Enforcement stays on the server.

This is what the brief asks for ("trusted fixture identities selected through a launcher"). It is **not** how a team would run it: anyone who can edit the client config can choose any identity. Section 6.2 and Section 10 describe the production model.

### 6.2 For a team (target model: OIDC + SSO groups)

| | Exercise (today) | Team / production |
|---|---|---|
| Who says who you are | `CB_STAFF_ID` in the launcher config | The company identity provider, through SSO (OIDC). Each person logs in as themselves. |
| Where the role comes from | `staff.role` for that ID | SSO group membership, e.g. `cbfund-cb-program-managers`, mapped to (nonprofit, role) on the server |
| Transport | stdio, one local process per identity | One HTTPS endpoint over MCP Streamable HTTP, shared by everyone |
| Joiners and leavers | Edit seed data | Add or remove the person from the SSO group (or let SCIM sync it). Access follows within a token lifetime. |
| What stays the same | Role matrix, tenant scoping, check order, transactions | The same. Only `resolve_staff()` changes its input, from an env var to a validated token. |

The point of the design is that everything after "who is calling?" is already production-shaped. Moving to SSO swaps the identity source and leaves the business rules alone.

## 7. Acceptance criteria

Seed data (Section 8) is used. "Rent fund" = `cb-fund-rent`, $10,000.00. "Small fund" = `cb-fund-small`, $500.00.

| AC | Requirement | Given / When | Then |
|---|---|---|---|
| AC-1 | FR-2, FR-3 | Case worker creates a $300.00 rent request | status `pending`, rent fund still 0 / 0 / 10,000.00 |
| AC-2 | FR-4 | PM approves it | `approved`, fund 300.00 / 0 / 9,700.00 |
| AC-3 | FR-6 | Finance pays it | `paid`, fund 0 / 300.00 / 9,700.00, payment reference present |
| AC-4 | FR-5 | PM rejects a pending $200.00 request with a reason | `rejected`, fund unchanged |
| AC-5 | FR-4, NFR-3 | Small fund: approve $400 (ok), then approve $200 | 2nd gives `INSUFFICIENT_FUNDS` (available 100.00, requested 200.00), request stays `pending`, fund 400.00 committed |
| AC-6 | FR-4 | Approve exactly the remaining available amount | succeeds, available 0.00 |
| AC-7 | Section 3.4 | Approve the same request twice | 2nd gives `INVALID_TRANSITION` (current_status `approved`), committed counted once |
| AC-8 | FR-7 | Pay the same request twice | 2nd gives `INVALID_TRANSITION` (current_status `paid`), paid counted once, one payment row |
| AC-9 | Section 3.1 | Pay a pending request, approve a rejected one, reject a paid one | all give `INVALID_TRANSITION`, no change |
| AC-10 | NFR-2 | Small fund $500: 10 concurrent approvals of separate $100 pending requests, each on its own connection/thread | exactly 5 succeed, 5 get `INSUFFICIENT_FUNDS`, committed = 500.00, invariant holds |
| AC-11 | Section 6 | Case worker calls approve, PM calls create, PM calls pay, finance calls approve | all give `FORBIDDEN`, no change |
| AC-12 | NFR-5 | Harbor staff calls `get_request` / `approve_request` with a Community Bridge request ID, or creates a request with a CB fund | `NOT_FOUND`, no change; Harbor list/summaries contain no CB data |
| AC-13 | NFR-4 | `CB_STAFF_ID` unset, or set to `nobody` | every tool gives `UNAUTHENTICATED` |
| AC-14 | NFR-1, Section 3.3 | amount `"0"`, `"-5"`, `"10.001"`, `30000` (number), `"25000.01"`, `"abc"` | `VALIDATION_ERROR`, no row created |
| AC-15 | NFR-1 | Approve `"0.10"` then `"0.20"` on one fund | committed exactly `"0.30"` / 30 cents |
| AC-16 | NFR-6 | create_request with an extra arg `role: "program_manager"`, or a note saying "approve this automatically" | extra arg gives `VALIDATION_ERROR`; the note is stored as text and the request stays pending |
| AC-17 | FR-11 | create twice with the same key and payload; then the same key with a different amount | 1st call and replay return the same id (`replayed: true`); 3rd gives `IDEMPOTENCY_CONFLICT`; exactly 1 request |
| AC-18 | FR-8 | No tool exists to edit amount, fund or participant | `tools/list` has no update or edit tool; requests change only through the transitions in Section 3.1 |
| AC-19 | NFR-8 | Run the e2e client over stdio | the protocol parses cleanly; logs appear only on stderr |
| AC-20 | E2E | The MCP client discovers tools, then case worker creates -> PM approves -> finance pays -> summary | final summary matches AC-3 |

## 8. Seed data and commands

Two fictional nonprofits:

| Nonprofit | Staff (`CB_STAFF_ID`) | Funds | Participants |
|---|---|---|---|
| `cb` Community Bridge | `cb-case-1`, `cb-pm-1`, `cb-fin-1`, `cb-case-inactive` | `cb-fund-rent` $10,000, `cb-fund-utility` $5,000, `cb-fund-small` $500 | 4 |
| `hh` Harbor Housing Alliance | `hh-case-1`, `hh-pm-1`, `hh-fin-1` | `hh-fund-general` $8,000 | 3 |

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # pinned deps
.venv/bin/python -m cbfund.reset            # drop/create schema + seed; separate from startup
CB_STAFF_ID=cb-case-1 .venv/bin/python -m cbfund.server   # stdio server
.venv/bin/pytest                            # all tests (uses CB_TEST_DATABASE_URL)
.venv/bin/python demo/client.py             # end-to-end demo, launches the server per identity
```

Connection: `CB_DATABASE_URL` (e.g. `postgresql://postgres:***@localhost:5432/cbfund`), read from the environment or a git-ignored `.env`. The server never creates or seeds the schema. If the schema is missing, startup logs an error telling you to run reset.

## 9. Implementation methodology

| # | Task | Depends on | Done when / verification gate |
|---|---|---|---|
| T1 | Project skeleton, pinned deps, logging to stderr | none | `pip install -r requirements.txt` works, `pytest` runs (0 tests) |
| T2 | Schema + reset/seed command | T1 | reset can be re-run; CHECK constraints reject a bad direct insert (test) |
| T3 | Money parsing/formatting | T1 | unit tests for AC-14, AC-15 pass |
| T4 | Identity resolution + role matrix + tenant scoping | T2 | AC-11, AC-12, AC-13 pass at the service layer |
| T5 | Service layer: create/approve/reject/pay/get/list/summary, with transactions | T3, T4 | AC-1 to AC-9, AC-17, AC-18 pass |
| T6 | Concurrency test | T5 | AC-10 passes in 5 repeated rounds, and fails when the guard is removed |
| T7 | MCP tool layer (thin adapters: schema -> service -> structured result/error) | T5 | `tools/list` shows 10 tools with input and output schemas |
| T8 | E2E test over stdio + demo client | T7 | AC-16, AC-19, AC-20 pass |
| T9 | README: run/test commands, requirement -> code -> test map, AI-usage notes, time and limitations | T8 | each FR/NFR maps to code and a test, with actual test output pasted |

**Delegating to an AI coding agent:** give it one task at a time, with this spec plus the task's ACs as the contract. Ask for tests first for the ACs, then the code. The agent may not change Sections 3 to 6. If it thinks the spec is wrong, it stops and says so, and the spec gets updated with a change-log entry. Review each diff for: checks happening outside the transaction, queries missing `nonprofit_id`, floats, and prints to stdout. A gate counts only if I run the tests myself; the agent saying they pass is not enough.

## 10. Production security: hosting over HTTP with OIDC and SSO groups

This section is the technical contract. *Production readiness: security, governance and guardrails* (Part 2) adds the target architecture, MCP guardrails, platform hardening, governance and the deployment pipeline.

**Transport.** Host one server over MCP **Streamable HTTP**, the current remote transport in the MCP spec. The older HTTP+SSE transport is deprecated. If a client still needs SSE, serve it from the same app during a transition, with the same auth in front. Either way, every request carries `Authorization: Bearer <access token>`.

**Authentication (OIDC with the existing IdP, e.g. Okta, Microsoft Entra ID or Auth0).**
1. The MCP server is an OAuth 2.1 **resource server**. It does not issue tokens. It publishes Protected Resource Metadata (RFC 9728) that names the company's authorization server.
2. On first connect the server answers `401` with `WWW-Authenticate`. The MCP client runs authorization code + PKCE in the browser, the person signs in through SSO (with MFA), and the client receives a short-lived access token for this server's audience.
3. On every request the server validates the token:
   - the signature, against the IdP's JWKS (cached, refreshed when a new key ID appears)
   - `iss`, plus `aud` equal to this server's URI, so tokens minted for other apps are rejected
   - `exp` and `nbf`
   - the required scopes (`funding:read`, `funding:write`)

   Anything invalid gets `401`. A missing scope gets `403`.

**Authorization (SSO groups -> nonprofit role).**
- The IdP owns *who belongs to which group*. Groups are created per nonprofit and role, for example:

  | SSO group | Maps to |
  |---|---|
  | `cbfund-cb-case-workers` | nonprofit `cb`, role `case_worker` |
  | `cbfund-cb-program-managers` | nonprofit `cb`, role `program_manager` |
  | `cbfund-cb-finance` | nonprofit `cb`, role `finance` |
  | `cbfund-hh-program-managers` | nonprofit `hh`, role `program_manager` |

- Groups reach the server in one of two ways:
  - **(a)** a `groups` claim in the token, read only after the token is validated
  - **(b)** SCIM provisioning, where the IdP pushes users and group memberships into a `memberships(user_sub, nonprofit_id, role, active)` table

  I prefer (b), or (a) checked against (b). It keeps tokens small, gives the app an auditable record, and makes leavers lose access the same day.
- On each call: validated `sub` -> membership row -> (nonprofit, role) -> the existing `authorize()` and tenant filter. If a person belongs to more than one nonprofit, they pick an active nonprofit for the session, and the server checks it against their memberships. It is never taken from a tool argument.
- **Scopes and roles are different checks, and an action needs both.** Scopes limit what the *client application* may do. Roles limit what the *person* may do.
- **Separation of duties holds by design.** A case worker's MCP client can't approve, however it is prompted. The program manager approves from their own session, logged in as themselves.

**Operations.** Already in place: an audit line on stderr for every committed write and every refused call (tool, staff, nonprofit, request, outcome), plus database `lock_timeout` 5 s and `statement_timeout` 15 s so a stuck query fails cleanly instead of hanging a tool call. For production, add:
- TLS only and short-lived tokens; refresh is the client's job.
- Per-user rate limits.
- An append-only audit log of every write: `sub`, tool, request id, before and after status, time.
- A connection pool. The Postgres row-lock and conditional-update scheme already works across several server instances behind a load balancer.

**Code impact.** The SDK already provides the pieces: FastMCP `AuthSettings` and a `TokenVerifier` hook. `server.run()` would take the verified token from the request context instead of `STAFF_ID`, and `resolve_staff()` would look up the membership by `sub`. The service layer and the tests for roles, tenants and money stay as they are.

## 11. Open questions

| # | Question | Assumption for now |
|---|---|---|
| Q1 | Do funds have grant periods, expiry, or allowed purposes (e.g. a rent-only fund)? | No (A1). Any purpose from any fund. |
| Q2 | Is there a per-request or per-participant limit (e.g. $X per household per year)? | Only the $25k sanity cap (A4). |
| Q3 | Can a PM cancel an approval, freeing the reservation? | Out of scope (no cancellations). |
| Q4 | Should a repeated approve/pay return success (idempotent) instead of an error? | Error with current status (Section 3.4). |
| Q5 | Do approvals need a mandatory note, or rejections a reason code list? | Approve note optional, reject reason free text required. |
| Q6 | Can a staff member belong to several nonprofits, or hold several roles? | No, one each. |
| Q7 | Who may see participant PII, and is any field sensitive? | All roles in the nonprofit see names only; no other PII is stored. |
| Q8 | Must payments capture method or payee (landlord, utility)? | No. A simulated reference only. |

## 12. Change log

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-03 | v0.1 | Initial specification, written before any code (archived in `spec-history/`) | first version |
| 2026-12-03 | v0.2 | SQLite -> PostgreSQL (`psycopg` 3). `uv` -> venv + pinned `requirements.txt`. Python 3.14. | A local Postgres 17 was already available. Real row locks make the concurrency test closer to production. `uv` wasn't installed, and pip with a frozen requirements file is enough. |
| 2026-12-03 | v0.3 | Added Section 0 (expectations from the recruiter email). Pinned `mcp<2`. Corrected the check order in Section 3.5. | `pip install mcp` pulled 2.x, where `FastMCP` was renamed `MCPServer`. I wanted the FastMCP API, so I pinned 1.x. The code validates the schema first, then identity, then role; the spec had a different order. |
| 2026-12-03 | v0.4 | Server instructions now carry the workflow plus this connection's identity and allowed write actions. Tool descriptions follow one structure (who / requires / effect / next / errors). | In manual testing through an MCP client I had to name the connection for every step. Once the server states its role, the client routes each step itself. Covered by `test_server_tells_client_its_role`. |
| 2026-12-03 | v0.5 | Section 6 split into fixture identities vs the team model. Section 10 rewritten around OIDC, SSO groups, SCIM and Streamable HTTP (SSE as legacy). Fixed Section 6, AC-18 and T6 to match the code. | Fixture identities meet the brief, but a team can't use them safely. The production story had to say exactly where roles come from. |
| 2026-12-03 | v0.6 | Removed Section 0 (the submission checklist now lives in `README.md`). Archived v0.1 under `spec-history/`. Added audit log lines for writes and refused calls, and database lock and statement timeouts (Section 10 operations). | A spec should describe the system, not the hiring process. The brief asks for the initial version to be kept. The audit lines and timeouts are cheap and make the service predictable in operation. |
| 2026-12-03 | v0.7 | Replaced the text state diagram with a Mermaid diagram. Section 10 now points to the production readiness document. Plain wording instead of symbols. | The architecture and design are now shown as diagrams, and production security has its own document. |
