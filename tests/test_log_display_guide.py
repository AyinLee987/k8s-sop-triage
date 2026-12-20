"""One verified Showing all reminder per batch, with no extra reads or archived edits."""

from copy import deepcopy

import pytest
from test_drift_route_checks import _messages
from test_drift_verified_prompt import _boundaries, _tails
from test_route_counts import END, empty, success

from scripts import slow_window_prompt as loop
from triage import decision_log_limits, drift_prompt

_SUFFIX = "\n\n" + drift_prompt._COUNT_GUIDE + loop.handoff._GUIDE
_PREVIOUS = "\n\n" + drift_prompt._COUNT_GUIDE + loop.trial._HINT


def _page(**options):
    return success(**{"available": 1, "term": "request complete", **options})


def _batch(*pages):
    h = _messages(*pages)
    calls = [m["tool_calls"][0] for m in h[:-1:2]]
    for call in calls:
        call["type"] = "function"
    return [
        {"role": "user", "content": "ticket"},
        {"role": "assistant", "tool_calls": calls},
        *reversed(h[1:-1:2]),
        h[-1],
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_exact_study_wording_at_last_eligible_delivery_only(reverse):
    h = _batch(_page(matched=1), _page(), _page(matched=11))
    if reverse:
        h[2:4] = reversed(h[2:4])
    for index, msg in enumerate(h):
        msg["token_count"] = index + 1
    actor, rows, default = next(_boundaries(h))
    before = deepcopy(rows)

    def emit(h, cap=1024, enabled=True, compacted=False):
        return actor.next_verified_input(
            h, compacted=compacted, max_added_bytes=cap, log_display_guide=enabled
        )

    size = len(_SUFFIX.encode())
    assert default is None and not actor.first_verified
    assert emit(rows, size - 1) is emit(rows, enabled=1) is emit(rows, compacted=True) is None
    assert drift_prompt._prepare(rows, 1024, log_display_guide=True) is None
    actual = emit(rows, size)
    assert _tails(rows, actual) == [_SUFFIX]
    assert "token_count" not in actual[-2] and actual[-1] == rows[-1]
    assert emit(actual) is None and emit(rows[:-1]) is None
    numbers = {c["id"]: i for i, c in enumerate(rows[1]["tool_calls"], 1)}
    assert loop._restore(rows, actual, numbers, {2, 3}, text=loop.handoff._GUIDE) == (rows, size)
    actual[-2]["content"] = "changed"
    assert before == rows and not actor.first_verified


def test_mixed_batch_keeps_existing_definition_even_when_new_one_will_not_fit(monkeypatch):
    actor, rows, _ = next(_boundaries(_batch(_page(), success())))

    def emit(cap):
        return actor.next_verified_input(
            rows, compacted=False, max_added_bytes=cap, log_count_guide=True, log_display_guide=True
        )

    cap = len((_SUFFIX + _PREVIOUS).encode())
    assert _tails(rows, emit(cap)) == [_PREVIOUS, _SUFFIX]
    assert _tails(rows, emit(cap - 1)) == [_PREVIOUS]
    monkeypatch.setattr(decision_log_limits, "_full_displays", lambda _: 1 / 0)
    assert _tails(rows, emit(cap)) == [_PREVIOUS]


@pytest.mark.parametrize(
    "change",
    [
        "missing_line",
        "regex",
        "equal",
        "clipped",
        "empty",
        "future",
        "multiple",
        "status",
        "echo",
        "footer",
        "truncated",
        "marked",
        "mismatch",
    ],
)
def test_no_definition_without_verifiable_complete_display_and_gap(change):
    mock = {
        "regex": success(available=1),
        "equal": _page(matched=1),
        "clipped": _page(available=2),
        "empty": empty(),
    }
    h = _messages(mock.get(change, _page()))[:-1]
    req = h[0]["tool_calls"][0]["function"]
    reply = h[-1]
    text = reply["content"]
    if change == "future":
        at = "2026-01-01T00:01:00Z"
        req["arguments"] = req["arguments"].replace(END, at)
        reply["content"] = text.replace(END, at)
    elif change == "multiple":
        reply["content"] = text.replace(
            "Total logs found", "- Container(s): Multiple containers\nTotal logs found"
        )
    elif change == "status":
        reply["status"] = "error"
    elif change == "echo":
        reply["content"] = "unbound\n" + text
    elif change == "footer":
        reply["content"] = text.replace("Showing all 1 ", "Showing all 2 ")
    elif change == "truncated":
        reply["content"] = text[:-25]
    elif change == "marked":
        reply["content"] = text + _SUFFIX
    elif change == "mismatch":
        reply["content"] = text.replace('"message":"request complete"', '"message":"other"')
    elif change == "missing_line":
        reply["content"] = "\n".join(s for s in text.splitlines() if '"message":' not in s)
    if change not in mock and change != "status":
        assert reply["content"] != text
    result = drift_prompt._prepare(h, 1024, verified=True, log_display_guide=True)
    assert result is None or _SUFFIX not in result["messages"][-1]["content"]


def test_no_reuse_after_next_response_and_allowed_missing_null_exclusion():
    messages = _messages(_page(), empty())
    req = messages[0]["tool_calls"][0]["function"]
    field = ', "exclude_filter": null'
    assert field in req["arguments"]
    req["arguments"] = req["arguments"].replace(field, "")
    messages[1]["content"] = messages[1]["content"].replace(field, "")
    assert drift_prompt._prepare(messages[:2], 1024, verified=True, log_display_guide=True)
    assert drift_prompt._prepare(messages[:-1], 1024, verified=True, log_display_guide=True) is None
