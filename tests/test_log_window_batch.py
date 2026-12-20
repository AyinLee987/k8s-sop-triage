"""Only the original live invocation may supply time evidence for a completed batch."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from test_log_delivery import pair

from triage import drift_prompt, log_delivery
from triage import log_window_batch as batch


def _fixture(*, accept=True, wrong=False):
    items = []
    for i in range(2):
        req, call, msg = pair()
        prior = req.id
        req.id = call.tool_call_id = msg["tool_call_id"] = f"call-{i}"
        msg["content"] = msg["content"].replace(prior, req.id)
        items.append((req, call, msg))
    history = [
        {"role": "user", "content": "ticket"},
        {
            "role": "assistant",
            "tool_calls": [
                {"id": q.id, "type": "function", "function": vars(q.function).copy()} for q, _, _ in items
            ],
        },
    ]
    watch = batch.WindowBatch(history)
    executor = batch.WindowBatch(history) if wrong else watch
    tickets = []
    for i, (req, call, msg) in enumerate(reversed(items)):
        note = {"check": "window", "start_shift_ms": -i * 849, "end_shift_ms": -i * 301, "previous": "read"}
        with patch.object(log_delivery.log_observer, "profile", return_value=(call.result, note)) as profile:
            fetch = log_delivery.observe(lambda *_, r=call.result: r, window_bounds=True)

            def run(*, tool_to_call, owner=req, result=call, invoke=fetch):
                assert tool_to_call is owner and invoke(None, owner) is result.result
                return result

            actual, ticket = executor.invoke(run, tool_to_call=req)
            assert profile.call_count == 1 and actual is call and ticket is not None
        if accept:
            watch.accept(actual, ticket, msg)
        tickets.append((actual, ticket, msg))
        history.append(msg)
    return watch, history, tickets, items


def test_reverse_arrival_retains_issued_numbers_without_carryover():
    watch, history, *_ = _fixture()
    for row in history:
        row["token_count"] = 21
    before = deepcopy(history)
    actual = watch.input(history, compacted=False)
    assert actual[:2] == history[:2] and history == before
    assert "#2。" in actual[2]["content"] and "一致" in actual[2]["content"]
    assert "#1。" in actual[3]["content"] and "早 301" in actual[3]["content"]
    assert all("token_count" not in row for row in actual[-2:])
    assert not drift_prompt._clean(actual)
    assert watch.input(history, compacted=False) is history
    assert "private" not in repr(vars(watch))


@pytest.mark.parametrize(
    "problem",
    [
        "context",
        "arguments",
        "reply",
        "late",
        "compressed",
        "missing",
        "foreign",
        "duplicate",
        "wrong_name",
        "prior",
        "current",
        "invalid_budget",
    ],
)
def test_never_guess_when_message_context_or_provenance_changes(problem):
    watch, h, tickets, items = _fixture(wrong=problem == "foreign")
    if problem == "context":
        h[0]["content"] = "other"
    if problem == "arguments":
        h[1]["tool_calls"][0]["function"]["arguments"] += " "
    if problem == "reply":
        h[-1]["content"] += " altered"
    if problem == "late":
        h.append({"role": "assistant", "content": "answer"})
    if problem == "missing":
        h.pop()
    if problem == "duplicate":
        watch.accept(*tickets[0])
    if problem == "wrong_name":
        h[-1]["name"] = "other"
    existing = deepcopy(h)
    if problem == "prior":
        existing[0]["content"] += " other"
    if problem == "current":
        existing[-1]["content"] += " replacement"
    assert (
        watch.input(
            h,
            compacted=problem == "compressed",
            max_added_bytes=True if problem == "invalid_budget" else 1024,
            existing=existing,
        )
        is existing
    )
    assert len(items) == 2 and watch.input(h, compacted=False) is h


def test_one_byte_under_does_not_displace_existing_feedback_or_select_one_page():
    def run(cap):
        watch, h, *_ = _fixture()
        existing = deepcopy(h)
        existing[-1]["content"] += "\n\n" + drift_prompt._COUNT_GUIDE + drift_prompt._DISPLAY_TEXT
        out = watch.input(h, existing=existing, compacted=False, max_added_bytes=cap)
        added = sum(
            len(row["content"][len(old["content"]) :].encode())
            for row, old in zip(out[2:], h[2:], strict=True)
        )
        return out, existing, added

    all_notes, _, cap = run(1024)
    assert sum(batch._MARK in m["content"] for m in all_notes[2:]) == 2
    assert run(cap)[0] == all_notes
    one_short, previous, _ = run(cap - 1)
    assert one_short is previous and drift_prompt._DISPLAY_TEXT in previous[-1]["content"]


def test_bad_dispatch_never_retries_a_failed_backend():
    watch = batch.WindowBatch([])
    req, _, _ = pair()
    calls = []

    def fail(**options):
        calls.append(options)
        raise RuntimeError("failed")

    with pytest.raises(RuntimeError):
        watch.invoke(fail, tool_to_call=req)
    assert len(calls) == 1
