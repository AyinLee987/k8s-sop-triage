"""Closed-window post-edit controls. No history files or tool execution."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_log_funnel import INCLUDE, POD, STAMP, page
from test_log_stages import page as empty

from triage import log_recheck, log_retry, tool_evidence

_START = "2025-12-31T23:58:00Z"
_END = "2025-12-31T23:59:00Z"
_TOOL = log_retry.TOOL


def _row(style="nonempty", *, compact=False, multi=False, **change):
    params, body = page(total=1, matched=1, include=INCLUDE, exclude=None, excluded=0, available=1)
    params.update(start_time=_START, end_time=_END)
    body = body.replace(
        "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time",
        f"{_START} (UTC) to {_END} (UTC) (1 minute)",
    )
    if multi:
        body = body.replace("(1 minute)", "(1 minute)\n- Container(s): Multiple containers")
    if style == "empty":
        _, body = empty(total=100, matched=0, multi=multi, **params)
    if style == "repeat_text":
        body = log_retry.REPEAT_TEXT + ":\n\n"
    if compact:
        del params["exclude_filter"]
    return {**params, **change}, body


def _history(*rounds, reverse=False):
    messages = []
    count = 0
    for batch in rounds:
        requests, replies = [], []
        for params, body in batch:
            count += 1
            cid = f"private-{count}"
            args = json.dumps(params)
            requests.append({"id": cid, "type": "function", "function": {"name": _TOOL, "arguments": args}})
            header = tool_evidence._ECHO + args + tool_evidence._END
            meta = tool_evidence._META + json.dumps({"tool_name": _TOOL, "tool_call_id": cid})
            replies.append(
                {"role": "tool", "name": _TOOL, "tool_call_id": cid, "content": header + meta + body}
            )
        messages.append({"role": "assistant", "tool_calls": requests})
        messages.extend(reversed(replies) if reverse else replies)
    messages.append({"role": "assistant", "content": "answer"})
    return messages


def _view(messages, source=1):
    snapshot = deepcopy(messages)
    note = log_recheck.review(messages, source=source)
    assert snapshot == messages
    for value in (
        INCLUDE,
        POD,
        STAMP,
        "boutique",
        "private-",
        "LOG QUERY",
        _START,
        "filter",
        log_retry.REPEAT_TEXT,
    ):
        assert value not in repr(note)
    return note


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("style", ["nonempty", "empty", "repeat_text"])
@pytest.mark.parametrize("multi", [True, False])
def test_current_issue_and_own_page_are_separate(compact, style, multi):
    history = _history([_row()], [_row(style, compact=compact, multi=multi)])
    pending = _view(history[:-2])
    assert pending["pending"] == [2] and pending["last"] == []
    note = _view(history)
    assert note["source"] == 1 and not note["pending"]
    expected = {"turn": 2, "issued": 2, "state": style}
    if style != "repeat_text":
        expected.update(shown=int(style == "nonempty"), multiple_containers=multi)
    assert note["last"] == [expected]


@pytest.mark.parametrize("reverse", [False, True])
def test_all_matching_peers_survive_in_issue_order_and_a_new_batch_supersedes_them(reverse):
    messages = _history(
        [_row(), _row()],
        [_row("repeat_text"), _row(compact=True)],
        [_row(limit=2)],
        [_row("empty")],
        reverse=reverse,
    )
    note = _view(messages[:-2])
    assert note["pending"] == [6]
    assert [(r["issued"], r["turn"], r["state"]) for r in note["last"]] == [
        (3, 2, "repeat_text"),
        (4, 2, "nonempty"),
    ]
    assert len(note["advice"]) == 4
    assert _view(messages)["last"] == [
        {"turn": 4, "issued": 6, "state": "empty", "shown": 0, "multiple_containers": False}
    ]
    assert _view(_history([_row(), _row()])) is None


@pytest.mark.parametrize(
    "patch",
    [
        {"limit": 2},
        {"limit": True},
        {"filter": "other"},
        {"exclude_filter": ""},
        {"pod_name": "another"},
        {"namespace": "other"},
        {"start_time": "-60"},
        {"end_time": None},
        {"extra": None},
    ],
)
def test_different_queries_never_match_or_supply_a_receipt(patch):
    messages = _history([_row()], [_row(**patch)])
    assert _view(messages) is None and _view(messages[:-2]) is None


@pytest.mark.parametrize("status", ["error", "no_data", "success"])
def test_visible_repeat_text_does_not_prove_a_refusal(status):
    messages = _history([_row()], [_row("repeat_text")])
    messages[-2]["status"] = status
    assert _view(messages)["last"][0] == {"issued": 2, "turn": 2, "state": "repeat_text"}


@pytest.mark.parametrize("style", ["nonempty", "empty"])
@pytest.mark.parametrize(
    "change", ["echo", "header", "conflict", "unclosed", "count", "id", "status", "code", "error", "truncated"]
)
def test_reject_damaged_or_unclosed_pages(style, change):
    messages = _history([_row()], [_row(style)])
    reply = messages[-2]
    if change == "echo":
        reply["content"] = reply["content"].replace(POD, "another", 1)
    if change == "header":
        reply["content"] = reply["content"].split(tool_evidence._END)[1]
    if change == "conflict":
        reply["content"] = reply["content"].replace(_END, _START)
    if change == "unclosed":
        reply["content"] = reply["content"].replace(STAMP, _START)
    if change == "count":
        reply["content"] = reply["content"].replace("Display: Showing all", "Display: Showing all 987")
    if change == "id":
        reply["content"] = reply["content"].replace("private-2", "private-bad")
    if change == "status":
        reply["status"] = "success" if style == "empty" else "no_data"
    if change == "code":
        reply["return_code"] = 1
    if change == "error":
        reply["error"] = "private-invalid"
    if change == "truncated":
        reply["content"] = reply["content"][:-30]
    assert _view(messages)["last"] == [{"turn": 2, "issued": 2, "state": "unverified"}]


@pytest.mark.parametrize("source", [-1, 0, 1.0, True, 3, [], None])
def test_source_is_a_completed_number(source):
    assert _view(_history([_row()], [_row()]), source) is None


@pytest.mark.parametrize(
    "change", ["compact", "relative", "unfinished", "alias", "duplicate", "paused", "image"]
)
def test_reject_ambiguous_and_non_adoptable_sources(change):
    first = _row(compact=change == "compact", start_time="-60" if change == "relative" else _START)
    messages = _history([first], [_row()])
    if change == "unfinished":
        messages.pop(1)
    if change == "alias":
        messages[0]["tool_calls"][0]["arguments"] = "{}"
    if change == "duplicate":
        messages[-3]["tool_calls"][0]["id"] = "private-1"
    if change == "paused":
        messages[-3]["pending_approval"] = False
    if change == "image":
        messages[-2]["images"] = ["private"]
    assert _view(messages) is None
