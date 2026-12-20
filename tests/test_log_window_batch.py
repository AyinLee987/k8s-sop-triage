"""Only the original live invocation may supply time evidence for a completed batch."""

import json
from copy import deepcopy
from unittest.mock import patch

import pytest
from test_log_delivery import pair

from triage import drift_prompt, log_delivery
from triage import log_window_batch as batch


def _fixture(*, accept=True, wrong=False, empty=False, sources=False, streams=()):
    items = []
    for i in range(2):
        req, call, msg = pair()
        prior = req.id
        req.id = call.tool_call_id = msg["tool_call_id"] = f"call-{i}"
        msg["content"] = msg["content"].replace(prior, req.id)
        if empty:
            call.result.status = "no_data"
            call.result.params.update(
                start_time="2026-02-01T12:07:16.849Z", end_time="2026-02-01T12:07:17.301Z"
            )
            msg["content"] = (
                msg["content"]
                .replace(req.function.arguments, json.dumps(call.result.params))
                .replace("private row", "empty page")
            )
            req.function.arguments = json.dumps(call.result.params)
            call.result.data = "empty page"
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
    watch = batch.WindowBatch(history, fractional_only=empty, source_status=sources)
    executor = batch.WindowBatch(history) if wrong else watch
    tickets = []
    for i, (req, call, msg) in enumerate(reversed(items)):
        note = {"check": "window", "start_shift_ms": -i * 849, "end_shift_ms": -i * 301, "previous": "read"}
        if empty:
            note.update(start_shift_ms=-849, end_shift_ms=-301, requested_hits=i)
        if sources:
            note = {
                "check": "sources",
                "current": "read",
                "previous": "read",
                "window": note,
                "overlap": {"pairs": i + 1, "shown_pairs": 0},
            }
        if i in streams:
            note = {"check": "sources", "current": "read", "previous": "read", "streams": "different"}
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


def test_identical_empty_results_received_in_reverse_bind_different_counts():
    watch, history, *_ = _fixture(empty=True)
    assert history[-1]["content"].replace("call-0", "call-1") == history[-2]["content"]
    annotated = watch.input(history, compacted=False)
    for i, count in enumerate((0, 1)):
        text = annotated[2 + i]["content"]
        assert f"#{2 - i}。" in text and f"显示上限前有 {count} 行" in text


@pytest.mark.parametrize(
    "start,end,expected",
    [
        ("16.000", "17", False),
        ("16", "17.002", True),
        ("16.001", "17.000", True),
        ("16.001", "17.001", True),
        ("16.000001", "17", False),
        ("17", "16.001", False),
        ("17", None, False),
    ],
)
def test_fractional_only_checks_either_requested_endpoint_before_observing(start, end, expected):
    req, call, _ = pair()
    prefix = "2026-02-01T12:07:"
    params = call.result.params
    params.update(start_time=prefix + start + "Z", end_time=prefix + end + "Z" if end else None)
    req.function.arguments = json.dumps(params)
    history = [
        {
            "role": "assistant",
            "tool_calls": [{"id": req.id, "type": "function", "function": vars(req.function)}],
        }
    ]
    watch = batch.WindowBatch(history, fractional_only=True)
    calls = []
    fetch = log_delivery.observe(lambda *_: call.result, window_bounds=True)

    def invoke(*, tool_to_call):
        calls.append(tool_to_call)
        assert fetch(None, tool_to_call) is call.result
        return call

    outer = []
    token = log_delivery._ACTIVE.set(outer)
    try:
        with patch.object(
            log_delivery.log_observer, "profile", return_value=(call.result, {"check": "window"})
        ) as probe:
            result, ticket = watch.invoke(invoke, tool_to_call=req)
        assert result is call and calls == [req] and (ticket is not None) == expected
        assert probe.call_count == int(expected)
        assert log_delivery._ACTIVE.get() is outer and not outer
    finally:
        log_delivery._ACTIVE.reset(token)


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


def test_extra_counts_never_displace_host_source_or_clock_evidence():
    def run(cap):
        watch, h, *_ = _fixture(empty=True, sources=True)
        existing = deepcopy(h)
        existing[-1]["content"] += "\n\n" + drift_prompt._COUNT_GUIDE
        out = watch.input(h, existing=existing, compacted=False, max_added_bytes=cap)
        added = sum(
            len(row["content"][len(old["content"]) :].encode())
            for row, old in zip(out[2:], h[2:], strict=True)
        )
        assert drift_prompt._COUNT_GUIDE in out[-1]["content"]
        return out, added

    full, cap = run(1024)
    assert all(f"筛选前有 {i + 1} 对" in r["content"] for i, r in enumerate(full[2:]))
    assert run(cap)[0] == full
    basic, minimum = run(cap - 1)
    for r in basic[2:]:
        assert "匹配" not in r["content"] and "默认" in r["content"] and "时间筛选" in r["content"]
    assert run(minimum)[0] == basic
    assert all("默认" not in r["content"] for r in run(minimum - 1)[0][2:])


@pytest.mark.parametrize("position", [0, 1])
def test_stream_group_never_displaces_a_time_warning_or_host_text(position):
    marker = "\n\n" + drift_prompt._COUNT_GUIDE

    def invoke(cap):
        watch, h, *_ = _fixture(empty=True, sources=True, streams=(position,))
        host = deepcopy(h)
        host[2]["content"] += marker
        before = deepcopy(host)
        result = watch.input(h, existing=host, compacted=False, max_added_bytes=cap)
        assert host == before and result[2]["content"].startswith(host[2]["content"])
        assert watch.input(h, existing=host, compacted=False) is host
        return [r["content"][len(base["content"]) :] for r, base in zip(result[2:], host[2:], strict=True)]

    full = invoke(1024)
    assert "容器标签不同" in full[position]
    assert "时间筛选" in full[1 - position] and "匹配" in full[1 - position]
    base = invoke(len((marker + "".join(full)).encode()) - 1)
    assert "容器标签不同" in base[position] and "匹配" not in base[1 - position]
    minimum = len((marker + "".join(base)).encode())
    assert invoke(minimum) == base
    fallback = invoke(minimum - 1)
    assert not fallback[position] and "时间筛选" in fallback[1 - position]
    old_cost = len((marker + base[1 - position]).encode())
    assert invoke(old_cost)[1 - position] == base[1 - position]
    assert not any(invoke(old_cost - 1))


def test_pure_stream_batch_never_keeps_only_the_first_warning():
    def invoke(cap):
        watch, h, *_ = _fixture(empty=True, sources=True, streams=(0, 1))
        result = watch.input(h, compacted=False, max_added_bytes=cap)
        return [r["content"][len(base["content"]) :] for r, base in zip(result[2:], h[2:], strict=True)]

    full = invoke(1024)
    assert all("容器标签不同" in s for s in full)
    cost = len("".join(full).encode())
    assert invoke(cost) == full
    assert invoke(cost - 1) == ["", ""]
