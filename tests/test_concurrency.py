"""AC-10 / NFR-2: competing approvals cannot overspend a fund."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from cbfund import service as svc
from cbfund.service import AppError
from conftest import balances, call


def _race(request_ids):
    barrier = threading.Barrier(len(request_ids))

    def approve(rid):
        barrier.wait()  # release all threads at once; each has its own connection/transaction
        try:
            call("cb-pm-1", svc.approve_request, rid)
            return "ok"
        except AppError as e:
            return e.code

    with ThreadPoolExecutor(len(request_ids)) as pool:
        return list(pool.map(approve, request_ids))


@pytest.mark.parametrize("round_", range(5))
def test_concurrent_approvals_never_overspend(round_):
    # $500 fund, ten $100 requests approved simultaneously -> exactly five fit.
    ids = [call("cb-case-1", svc.create_request, "cb-p-2", "cb-fund-small", "transportation", "100.00")
           ["request"]["id"] for _ in range(10)]
    results = _race(ids)
    assert results.count("ok") == 5
    assert results.count("INSUFFICIENT_FUNDS") == 5
    assert balances("cb-fund-small") == (50_000, 0, 0)


def test_same_request_approved_concurrently_once():
    rid = call("cb-case-1", svc.create_request, "cb-p-2", "cb-fund-rent", "rent", "100.00")["request"]["id"]
    results = _race([rid] * 8)
    assert results.count("ok") == 1
    assert results.count("INVALID_TRANSITION") == 7
    assert balances("cb-fund-rent")[0] == 10_000
