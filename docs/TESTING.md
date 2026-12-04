# Testing and traceability

## Approach

I wrote tests against the acceptance criteria in spec Section 7, at three levels:

- **Service tests** (`tests/test_service.py`, 26 cases) call the business functions directly, each in its own transaction, exactly as the server does. After every failure case they also assert the fund balances, because "nothing changed" is half of what each requirement promises.
- **Concurrency tests** (`tests/test_concurrency.py`, 6 cases) start real threads, each with its own database connection, and release them together with a barrier.
- **End-to-end tests** (`tests/test_e2e_mcp.py`, 4 cases) start the actual server over stdio with the official MCP client and talk to it the way Claude would.

Every test starts from a freshly reset `cbfund_test` database. During runs, the server's stderr shows one audit line per committed write and per refused call, which is how I spot-checked the logging.

## Results

```
$ .venv/bin/pytest -q
....................................                                     [100%]
36 passed in 6.01s
```

That's the actual output from the final run. Nothing is skipped and nothing is marked expected-to-fail.

## Verifying that competing approvals can't overspend

`test_concurrent_approvals_never_overspend` creates ten $100 requests against the $500 Transportation Micro Fund and approves all ten at the same moment from ten threads. Exactly five succeed, five get `INSUFFICIENT_FUNDS`, and committed ends at exactly $500.00. It runs five rounds. A second test approves the same request from eight threads at once, and exactly one succeeds.

All of this passed on the first run, which made me suspicious that the test wasn't really racing. So I broke the guard on purpose. I replaced the conditional update with a naive "read the balance, sleep 50 ms, then write" and removed the `WHERE` clause. The concurrency tests then failed, with PostgreSQL rejecting the write:

```
psycopg.errors.CheckViolation: new row for relation "funds" violates check constraint "funds_check"
DETAIL:  Failing row contains (cb-fund-small, cb, Transportation Micro Fund, 50000, 60000, 0).
```

That shows two things. The test does produce real contention: $600 tried to commit against a $500 fund. And the table constraint holds even when application code is wrong. Afterwards I restored the real code and the suite passed again.

## Manual check through an MCP client

I also connected an MCP client (Claude Code, using `.mcp.json`) to the four configured servers and ran the full flow and the failure cases by hand: create, approve, pay, summary, then paying twice, the wrong role, the other nonprofit, too large an amount, and three decimal places. Every call returned the expected result and code, and the balances stayed at $300 paid, $0 committed and $9,700 available throughout.

## Requirement, implementation and test mapping

| Requirement | Implementation | Tests |
|---|---|---|
| FR-1 look up participants and funds | `service.list_participants`, `list_funds` | `test_cross_nonprofit_access`, `test_role_restrictions` |
| FR-2, FR-3 submit; no money moves | `service.create_request` | `test_create_approve_pay_worked_example` |
| FR-4 approve reserves the full amount | `service.approve_request` | `test_create_approve_pay_worked_example`, `test_insufficient_funds_and_exact_remaining` |
| FR-5 reject leaves funding unchanged | `service.reject_request` | `test_reject_leaves_funding_unchanged` |
| FR-6, FR-7 pay once, committed moves to paid | `service.record_payment`, `UNIQUE(payments.request_id)` | `test_repeated_approve_and_pay`, `test_create_approve_pay_worked_example` |
| FR-8 no edits after submission | no update tools; status only changes through transitions | `test_tools_have_schemas_and_no_edit_tool` |
| FR-9, FR-10 retrieve requests and summaries | `get_request`, `list_requests`, `get_funding_summary` | `test_counters_match_request_sums`, `test_demo_flow_end_to_end` |
| FR-11 idempotent submission | `create_request` with `ON CONFLICT` on the key | `test_idempotent_create` |
| Section 3.1 allowed transitions only | `service._lock_request` | `test_invalid_transitions` |
| NFR-1 exact cents | `parse_amount`, `fmt`, `BIGINT` columns | `test_exact_cent_arithmetic`, `test_invalid_amounts_create_nothing` |
| NFR-2 atomic approval | row lock + conditional `UPDATE` + `CHECK` | `test_concurrent_approvals_never_overspend`, `test_same_request_approved_concurrently_once` |
| NFR-3 failures change nothing | one transaction per call (`server.run`) | balance assertions in every failure test |
| NFR-4 missing or unknown identity rejected | `service.resolve_staff`, `server.main` | `test_missing_unknown_inactive_identity`, `test_protocol_errors` |
| NFR-5 own nonprofit only | `nonprofit_id` filter on every query | `test_cross_nonprofit_access`, `test_protocol_errors` |
| NFR-6 arguments and text grant nothing | `StrictFastMCP` rejects unknown args; text stored as data | `test_protocol_errors`, `test_note_text_grants_nothing` |
| NFR-7 reset separate from startup | `cbfund/reset.py` | used before every test |
| NFR-8 logs kept off stdout | `db.setup_logging` writes to stderr | all end-to-end tests (protocol parses cleanly) |
| NFR-9 input and output schemas | Pydantic output models in `server.py` | `test_tools_have_schemas_and_no_edit_tool` |
| Section 5 client told its role | `server.identity_instructions` | `test_server_tells_client_its_role` |

## Not tested

- HTTP transport and OAuth/SSO. Out of scope; designed in spec Section 10.
- Load and performance testing.
- Python versions other than 3.14 and Postgres versions other than 17.
- Which connection an assistant picks for each step. I checked it by hand, but it depends on the client, so there's no automated test. The server-side role check is tested, and it is what actually protects the data.
