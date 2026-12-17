"""Independent refutation and missing-evidence coordinates from synthetic visible pages."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_decision_correction import _feed
from test_decision_log_repeat import _broken
from test_log_correction import _actor
from test_log_recheck import INCLUDE, POD, _history, _row
from test_visible_failures import CODE, pair

from triage import log_claim

_DENIAL = "日志中没有 HTTP 500"


def _answer(*rounds, obj="frontend", why=_DENIAL, **options):
    messages = _history(*rounds, **options)
    report = {
        "root_causes": [],
        "not_causes": [{"object": "redis-cart", "why": "未核实"}, {"object": obj, "why": why}],
        "unexplained": [],
        "explanation": "未定位",
    }
    messages[-1]["content"] = json.dumps(report, ensure_ascii=False)
    return messages


def _page(status=500, request="private-id", *, when="2025-12-31T23:58:30.123Z", **options):
    params, body = _row(**options)
    row = pair(request, **{CODE: status, "timestamp": when, "extra": INCLUDE})[1]
    return params, json.dumps(row) + "\n" + body.split("\n", 1)[1]


def _read(messages, source=1):
    saved = deepcopy(messages)
    result = log_claim.review(messages, source=source)
    assert saved == messages
    assert all(value not in repr(result) for value in ("private", INCLUDE, POD, "未定位", _DENIAL, "2025-"))
    return result


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("status", [200, 500])
@pytest.mark.parametrize("compact", [False, True])
def test_missing_followup_and_first_witness_are_independent(reverse, status, compact):
    data = _answer(
        [_row(limit=3), _page(status)],
        [_row("repeat_text", compact=compact), _row("empty")],
        [_row(limit=2)],
        reverse=reverse,
        obj=f"boutique/pod/{POD}",
    )
    assert _read(data, source=2) == {
        "version": 1,
        "source": 2,
        "field": "not_causes.1.why",
        "measure": "http_500",
        "state": "counterexample" if status == 500 else "incomplete",
        "witness": {"turn": 1, "issued": 2, "completion_line": 1} if status == 500 else None,
        "missing": [{"turn": 2, "issued": 3}],
    }


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize(
    "code,why,measure", [(500, _DENIAL, "http_500"), (503, "未见 HTTP 5xx 日志", "http_5xx")]
)
def test_newest_equivalent_success_retires_only_the_gap(compact, code, why, measure):
    data = _answer([_page(200)], [_row("repeat_text")], [_page(code, "other", compact=compact)], why=why)
    note = _read(data)
    assert note["witness"] == {"turn": 3, "issued": 3, "completion_line": 1}
    assert note["missing"] == [] and note["measure"] == measure
    assert _read(_answer([_page(200)], [_row("repeat_text")], [_row("empty")])) is None


@pytest.mark.parametrize(
    "why", ["取样时日志无错误", "近期日志未见 500", "日志没有错误", "日志无 HTTP 500，除一例外"]
)
def test_qualified_or_unrelated_claims_are_not_checked(why):
    assert _read(_answer([_page()], [_row("repeat_text")], why=why)) is None


@pytest.mark.parametrize(
    "obj", ["other/frontend", "frontend-not-this-pod", "frontend 或 worker", "cartservice"]
)
def test_other_target_does_not_inherit_a_witness_or_a_gap(obj):
    assert _read(_answer([_page()], [_row("repeat_text")], obj=obj)) is None


@pytest.mark.parametrize(
    "change", ["schema", "duplicate", "preamble", "two", "token", "reasoning", "bad_id", "pending"]
)
def test_no_malformed_or_ambiguous_final(change):
    data = _answer([_page()], [_row("repeat_text")])
    answer = data[-1]
    text = answer["content"]
    report = json.loads(text)
    if change == "schema":
        del report["explanation"]
        answer["content"] = json.dumps(report)
    elif change == "duplicate":
        answer["content"] = '{"root_causes":[],' + text[1:]
    elif change == "preamble":
        answer["content"] = "只谈取样时。\n~~~json\n" + text + "\n~~~"
    elif change == "two":
        report["not_causes"].append(report["not_causes"][-1])
        answer["content"] = json.dumps(report)
    elif change == "token":
        answer["token_count"] = 5
    elif change == "reasoning":
        answer["reasoning_content"] = {}
    elif change == "bad_id":
        data[1]["tool_call_id"] = "unknown"
    else:
        del data[-2]
    assert _read(data) is None


@pytest.mark.parametrize("status", [200, 503])
def test_never_use_peers_or_different_scopes_or_infer_gaps(status):
    assert _read(_answer([_page(status), _page(500, "peer")])) is None
    assert _read(_answer([_page(status)], [_page(500, "other", limit=3)])) is None
    for options in ({"pod_name": "frontend-different"}, {"start_time": "2025-12-31T23:57:00Z"}):
        assert _read(_answer([_page(status)], [_row("repeat_text", **options)])) is None


def test_only_unambiguous_witnesses_with_a_valid_application_clock():
    assert _read(_answer([_page()], [_page(200, compact=True)])) is None
    assert _read(_answer([_page()], [_page(200, limit=3)])) is None
    assert _read(_answer([_page(multi=True)])) is None
    assert _read(_answer([_page(when="2025-12-31T23:59:00.001Z")])) is None
    assert (
        _read(
            _answer(
                [_page(pod_name="frontend-cartservice-test")],
                [_row("repeat_text", pod_name="frontend-cartservice-test")],
            )
        )
        is None
    )
    for source in (True, 0, -1, 2, 1.0):
        assert _read(_answer([_page()]), source=source) is None


@pytest.mark.parametrize("adopt", [True, False])
def test_hook_requires_adoption_and_never_rewrites_the_answer(adopt):
    messages = _answer([_page()], [_row("repeat_text")])
    guard = _actor()
    changed, first = _feed(guard, [], _broken(messages[0]) if adopt else messages[0])
    assert changed == adopt and first == messages[0] and not guard.latest.get("log_claim")
    _feed(guard, messages[:2], messages[2])
    assert not guard.latest.get("log_claim")
    changed, final = _feed(guard, messages[:-1], messages[-1])
    assert not changed and final["content"] == messages[-1]["content"]
    if adopt:
        assert guard.latest["log_claim"] == _read(messages)
        assert guard.latest["log_recheck"]["last"][0]["state"] == "repeat_text"
    else:
        assert "log_claim" not in guard.latest
