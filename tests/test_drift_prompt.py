"""Opt-in input at the next call only. All requests and replies are fabricated."""

from copy import deepcopy

import pytest
from test_decision_drift_observer import (
    _ARGS,
    DriftObserver,
    _choose,
    _inspect,
    _model,
    _tools,
)
from test_decision_filters import _messages, _origin
from test_decision_status import _ID, _TIME, sample

from triage import drift_prompt


def _session(*batch):
    rows = _messages(*batch, batch=len(batch))[:-1]
    o = DriftObserver([], **_ARGS)
    m = _model(rows[0])
    _inspect(o, m)
    _choose(o, [], m, tools=_tools())
    assert o.active
    for index, message in enumerate(rows):
        message["token_count"] = 100 + index
    return o, rows


def _read(actor, history, limit=1024, compacted=False):
    before = deepcopy((history, actor.current, actor.first_issue))
    result = actor.next_log_input(history, compacted=compacted, max_added_bytes=limit)
    assert before == (history, actor.current, actor.first_issue)
    return result


def test_reversed_replies_edit_only_their_own_temporary_input():
    actor, h = _session(sample(), _origin(), sample("unreadable"))
    draft = _read(actor, h)
    assert draft[:2] == h[:2]
    added = 0
    for i, fragment in [(2, "发出 #2"), (3, "发出 #1")]:
        source = h[i]["content"]
        assert draft[i]["content"].startswith(source)
        suffix = draft[i]["content"][len(source) :]
        assert suffix.startswith("\n\n" + drift_prompt._MARK) and fragment in suffix
        assert all(
            x not in suffix
            for x in ("private", "frontend", _ID, _TIME, "boutique", "ERROR", "PATTERN", "tool_call_id")
        )
        assert draft[i] == {
            **{k: v for k, v in h[i].items() if k != "token_count"},
            "content": source + suffix,
        }
        added += len(suffix.encode("utf8"))
    assert "排除了全部 2 行" in draft[2]["content"]
    assert "若目标是查 HTTP 500" in draft[3]["content"] and "1 行未展示" in draft[3]["content"]
    assert _read(actor, h, added) == draft
    assert _read(actor, h, added - 1) is None
    assert _read(actor, draft) is None
    draft[0]["tool_calls"].clear()
    draft[1]["content"] = "changed"
    assert h[0]["tool_calls"] and h[1]["content"] != "changed"


def test_zero_match_is_not_a_claim_that_rows_were_removed():
    actor, h = _session(_origin(matched=0))
    tail = _read(actor, h)[1]["content"][len(h[1]["content"]) :]
    assert "没有实际删掉" in tail and "排除了全部" not in tail


@pytest.mark.parametrize("v", [0, 1, -1, 1.0, False, True, None, "2048"])
def test_no_advertised_room_means_no_change(v):
    actor, h = _session(sample())
    assert _read(actor, h, v) is None


@pytest.mark.parametrize(
    "problem",
    [
        "choice",
        "orphan",
        "swapped",
        "incomplete",
        "duplicate",
        "wrong_tool",
        "header",
        "cached",
        "marked",
        "unsigned",
        "load",
        "sibling",
        "count",
        "extra",
    ],
)
def test_fail_closed_on_partial_or_ambiguous_history(problem):
    actor, h = _session(sample(), _origin())
    if problem == "choice":
        _inspect(actor, _model({"role": "assistant", "content": "new"}))
    elif problem == "orphan":
        h[-1]["tool_call_id"] = "not sent"
    elif problem == "swapped":
        h = _messages(_origin(), sample(), batch=2)[:-1]
    elif problem == "incomplete":
        h.pop()
    elif problem == "duplicate":
        h.append(deepcopy(h[-1]))
    elif problem == "wrong_tool":
        h[-1]["name"] = "other"
    elif problem == "header":
        h[0]["tool_calls"][0]["function"]["arguments"] = "{}"
    elif problem == "cached":
        h[-1]["token_count"] = True
    elif problem == "marked":
        h[-1]["content"] += "\n" + drift_prompt._MARK
    elif problem == "unsigned":
        h[-1]["signature"] = "other"
    elif problem == "load":
        h.insert(0, {"role": "user", "content": "unrelated"})
    elif problem == "sibling":
        h[1]["images"] = ["other"]
    elif problem == "count":
        h[1]["token_count"] = -1
    else:
        h[1]["other"] = "value"
    assert _read(actor, h) is None


def test_no_stale_note_after_new_choice_or_inactive_session():
    actor, h = _session(sample())
    assert _read(actor, h, compacted=True) is _read(actor, h, compacted=0) is None
    assert _read(actor, h)
    next_msg, reply = _messages(sample("broken"))[:-1]
    next_msg["tool_calls"][0]["id"] = "second"
    reply["tool_call_id"] = "second"
    model = _model(next_msg)
    _inspect(actor, model)
    _choose(actor, h, model, tools=_tools())
    assert actor.active and _read(actor, [*h, next_msg, reply]) is None
    actor.active = False
    assert _read(actor, h) is None
