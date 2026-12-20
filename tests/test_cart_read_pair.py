"""Tests for the private pairing lifetime, independent of the pinned dispatcher matrix."""

import json
import pickle
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_cart_write_repair import ARGS, BASE
from test_log_delivery import pair as double

from scripts import cart_read_pair_repro as lab
from triage import cart_read_pair as check
from triage import log_delivery as delivery


def _history():
    return [{"role": "user", "content": "private issue"}]


def _invoke(
    pair,
    history,
    index,
    *,
    content="private event",
    stamp=BASE + 505,
    changes=None,
    duplicate=False,
    hook=None,
    body=None,
):
    req, call, msg = double()
    if body is not None:
        msg["content"] = msg["content"].removesuffix(call.result.data) + body
        call.result.data = body
    cid = f"read-{index}"
    msg["content"] = msg["content"].replace('"synthetic"', json.dumps(cid))
    req.id = call.tool_call_id = msg["tool_call_id"] = cid
    params = {**ARGS, **(changes or {})}
    raw = json.dumps(params)
    msg["content"] = msg["content"].replace(req.function.arguments, raw)
    req.function.arguments = raw
    call.result.params = params

    def backend(_fn, _tool, _request, *, cart_rows=None, **_):
        if hook:
            hook(cart_rows)
        for _ in range(2 if duplicate else 1):
            if cart_rows:
                check._capture(
                    cart_rows,
                    [SimpleNamespace(timestamp_ms=stamp, content=content)],
                    params,
                    {0},
                    [0] if index == 2 else [],
                )
        return call.result, {"check": "cart_completions", "current": "read", "previous": "read"}

    def run(request):
        assert request is req
        assert wrapper(None, req) is call.result
        return call

    wrapper = delivery.observe(lambda *_: call.result, cart_completions=True)
    with patch.object(delivery.log_observer, "profile", backend):
        lab.draft(history, req)
        executed, ticket = pair.dispatch(history, run, req)
    assert executed is call
    out = SimpleNamespace(request=req, call=call, receipt=ticket, message=msg)
    history.append(msg)
    return out


def _closed(owner):
    assert owner._state == "closed"
    assert all(
        getattr(owner, k) is None
        for k in (
            "_key",
            "_first",
            "_ticket",
            "_prefix",
            "_receipt",
            "_pending",
            "_history",
            "_token",
            "_bound",
            "_limit_step",
        )
    )


def _first(owner, h):
    a = _invoke(owner, h, 1)
    assert owner.accept(h, a.call, a.receipt, compacted=False) is None
    assert owner._state == "ready"
    return a


def test_private_lifetime_and_no_message_edits():
    h = _history()
    with check.Followup() as owner:
        first = _first(owner, h)
        assert all(type(k) is bytes and len(k) == 32 for k in owner._first.inputs)
        with pytest.raises(TypeError):
            pickle.dumps(owner)
        assert "private" not in repr(owner) + repr(first.receipt)
        b = _invoke(owner, h, 2)
        data = json.dumps(h)
        out = owner.accept(h, b.call, b.receipt, compacted=False)
        assert out["gained"] == 1 and out["first"]["issued"] == 1 and out["second"]["issued"] == 2
        assert not any(s in json.dumps(out) for s in ("private", "2025", "frontend", "read-"))
        assert json.dumps(h) == data
        _closed(owner)
        assert owner.accept(h, b.call, b.receipt, compacted=False) is None
    with pytest.raises(ValueError):
        owner.__enter__()


@pytest.mark.parametrize(
    "fault",
    [
        "changed_first",
        "changed_user",
        "changed_last",
        "draft",
        "duplicate",
        "reaccept",
        "compact",
        "same_id",
        "same_pod_shorter",
        "new_pod",
        "insert",
        "swapped",
        "tamper",
        "stale",
    ],
)
def test_wrong_scope_and_foreign_or_stale_receipts(fault):
    with check.Followup() as owner:
        h = _history()
        a = _first(owner, h)
        if fault == "reaccept":
            assert owner.accept(h, a.call, a.receipt, compacted=False) is None
            _closed(owner)
            return
        edits = {
            "new_pod": {"pod_name": "frontend-other"},
            "same_pod_shorter": {"start_time": "2025-01-01T00:00:00.600Z"},
        }
        b = _invoke(
            owner, h, 1 if fault == "same_id" else 2, changes=edits.get(fault), duplicate=fault == "duplicate"
        )
        if fault in edits or fault == "duplicate":
            assert b.receipt.visible(b.request, b.call, b.message)["check"] == "cart_completions"
        if fault == "changed_first":
            h[2]["content"] += "!"
        if fault == "changed_user":
            h[0]["content"] += "!"
        if fault == "changed_last":
            h[-1]["content"] += "!"
        if fault == "draft":
            h[-2]["tool_calls"][0]["function"]["arguments"] += " "
        if fault == "insert":
            h.insert(-2, {"role": "user", "content": "new"})
        if fault == "swapped":
            b.call = a.call
        if fault == "tamper":
            b.call.result.data += "!"
        if fault == "stale":
            b.receipt = a.receipt
        assert owner.accept(h, b.call, b.receipt, compacted=fault == "compact") is None
        _closed(owner)


def test_equal_messages_different_container_clocks():
    with check.Followup() as owner:
        h = _history()
        _first(owner, h)
        b = _invoke(owner, h, 2, stamp=BASE + 506)
        info = owner.accept(h, b.call, b.receipt, compacted=False)
        assert info["not_matched"] == info["additional_shown"] == 1 and not info["gained"]


def test_equal_inputs_per_owner_and_foreign_ticket():
    with check.Followup() as p, check.Followup() as q:
        left, right = _history(), _history()
        _first(p, left)
        _first(q, right)
        assert p._first.inputs.keys().isdisjoint(q._first.inputs)
        a = _invoke(p, left, 2)
        b = _invoke(q, right, 2)
        assert p.accept(left, b.call, b.receipt, compacted=False) is None
        assert q.accept(right, b.call, b.receipt, compacted=False)["gained"] == 1
        assert a.receipt.visible(a.request, a.call, a.message)
        _closed(p)


def test_abort_invoke_is_not_retried():
    attempted = []

    def fail(request):
        attempted.append(request.id)
        raise RuntimeError("stopped")

    with check.Followup() as owner:
        h = _history()
        _first(owner, h)
        req = double()[0]
        lab.draft(h, req)
        with pytest.raises(RuntimeError):
            owner.dispatch(h, fail, req)
        _closed(owner)
    assert len(attempted) == 1


def test_close_if_cancelled_before_completion():
    with check.Followup() as owner:
        _first(owner, _history())
    _closed(owner)


def test_overlap_fails_closed_without_dropping_backend():
    barrier = Barrier(2, timeout=10)

    def run(req):
        barrier.wait()
        return req

    with check.Followup() as owner, ThreadPoolExecutor(max_workers=2) as pool:
        requests = [double()[0], double()[0]]
        h = _history()
        lab.draft(h, requests[0])
        futures = [pool.submit(owner.dispatch, h, run, req) for req in requests]
        assert [f.result() for f in futures] == [(req, None) for req in requests]
        _closed(owner)


def test_duplicate_multiplicity_at_every_stage():
    for total, read in product(range(4), repeat=2):
        for a, b in product(range(total + 1), range(read + 1)):
            before = SimpleNamespace(inputs=Counter(k=total), visible=Counter(k=a))
            after = SimpleNamespace(inputs=Counter(k=read), visible=Counter(k=b))
            data = check._coverage(before, after)
            combined = min(total, max(a, b))
            assert data["initial"] + data["gained"] == combined
            assert data["not_shown"] == max(0, min(total, read) - combined)
            assert data["not_matched"] == total - max(combined, min(total, read))


@pytest.mark.parametrize("step", ["accept_first", "dispatch_second", "accept_second"])
def test_indistinguishable_histories_cannot_exchange_evidence(step):
    with check.Followup() as owner, check.Followup() as other:
        left, right = _history(), _history()
        a = _invoke(owner, left, 1)
        _first(other, right)
        assert left == right and left is not right
        assert (
            owner.accept(right if step == "accept_first" else left, a.call, a.receipt, compacted=False)
            is None
        )
        if step != "accept_first":
            h = right if step == "dispatch_second" else left
            b = _invoke(owner, h, 2)
            if step == "accept_second":
                _invoke(other, right, 2)
                assert left == right
            assert owner.accept(right, b.call, b.receipt, compacted=False) is None
            assert b.receipt.visible(b.request, b.call, b.message)
        _closed(owner)


def test_no_raw_callback_or_late_capture():
    seen = []
    check._capture(seen.append, None, None, None, None)
    assert not seen
    with check.Followup() as owner:
        h = _history()
        a = _invoke(owner, h, 1, hook=seen.append)
        assert owner.accept(h, a.call, a.receipt, compacted=False) is None

        def late(slot):
            assert slot[1] is not seen[0][1]
            check._capture(seen[0], None, None, None, None)

        b = _invoke(owner, h, 2, hook=late)
        assert owner.accept(h, b.call, b.receipt, compacted=False)["gained"] == 1
        _closed(owner)


def test_reject_change_before_first_acceptance():
    with check.Followup() as owner:
        h = _history()
        a = _invoke(owner, h, 1)
        h[0]["content"] = "another"
        assert owner.accept(h, a.call, a.receipt, compacted=False) is None
        _closed(owner)


@pytest.mark.parametrize("discrepancy", ["wrong_id", "args", "extra", "missing"])
def test_unrelated_draft_disables_only_comparison(discrepancy):
    with check.Followup() as owner:
        h, req = _history(), double()[0]
        lab.draft(h, req)
        item = h[-1]["tool_calls"][0]
        if discrepancy == "wrong_id":
            item["id"] += "wrong"
        if discrepancy == "args":
            item["function"]["arguments"] += " "
        if discrepancy == "extra":
            h[-1]["tool_calls"].append({**item, "id": "another"})
        if discrepancy == "missing":
            h.pop()
        calls = []

        def run(request):
            calls.append(request)
            assert owner._state == "closed"
            return request

        assert owner.dispatch(h, run, req) == (req, None)
        assert calls == [req]
        _closed(owner)
