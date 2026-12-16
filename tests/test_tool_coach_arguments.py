"""Query argument suggestions from synthetic message prefixes only."""

import json
import re
from copy import deepcopy

import pytest
from test_query_arguments import _FILTER, _LABEL, broken
from test_query_arguments_history import _control, _history
from test_query_comparison import KIND, MISSING
from test_query_visibility import PRIVATE
from test_tool_localization_query import _table
from test_trajectory_cost import SECRET

from triage import coach_feedback, tool_coach


def _prefix(*turns):
    return _history(*turns)["messages"][:-1]


def _advise(messages):
    original = deepcopy(messages)
    items = tool_coach.advise_query_arguments(messages)
    assert isinstance(items, tuple)
    before = deepcopy(items)
    summaries = [row.summary for row in items]
    public = repr(items) + json.dumps(summaries, ensure_ascii=False, allow_nan=False)
    for item in items:
        assert isinstance(item, tool_coach.Advice)
        text = tool_coach.describe(item)
        assert re.search(r"[\u4e00-\u9fff]", text)
        public += text
    assert items == before and messages == original
    for marker in (
        _FILTER, _LABEL, SECRET, PRIVATE, KIND, MISSING, "private-", ".metadata.name", ".spec.",
        "boutique", "tool_call_id", "tool_call_metadata", "kubernetes_", "jq_expr",
    ):
        assert marker not in public
    return items


def _expect(item, kind, issued=1, turn=1, visible=2, matches=(), field=None):
    field = field or ("filter_pattern" if kind == "table" else "label_selector")
    assert item.summary == {
        "issued": issued,
        "turn": turn,
        "visible_from": visible,
        "code": "query_unquoted",
        "kind": kind,
        "field": field,
        "action": "verify" if matches else "preview",
        "edits": [] if matches else ["quote_value"],
        "already_issued": list(matches),
    }
    description = tool_coach.describe(item)
    assert field in description
    if matches:
        assert item.params is None
        assert "核实" in description and "不重复" in description
    else:
        assert "双引号" in description
        raw = broken(kind, field)
        value = _FILTER if field == "filter_pattern" else _LABEL
        assert item.params == json.loads(raw.replace(value, json.dumps(value)))


@pytest.mark.parametrize(
    "kind,field", [("table", "filter_pattern"), ("table", "label_selector"), ("jq", "label_selector")]
)
def test_preview_only_after_reply_without_changing_v1(kind, field):
    prefix = _prefix([kind])
    request = prefix[2]["tool_calls"][0]
    request["function"]["arguments"] = broken(kind, field)
    assert _advise(prefix[:-1]) == ()
    (item,) = _advise(prefix)
    _expect(item, kind, field=field)
    assert tool_coach.advise(prefix) == ()
    assert coach_feedback.hint(request, prefix[-1]) is None
    assert coach_feedback.visible(request, prefix[-1]) == (prefix[-1], False)


def test_parallel_replies_are_sorted_by_issuance_and_do_not_replace_v1_advice():
    prefix = _prefix(["jq", _table(), "table"])
    first, last = _advise(tuple(prefix))
    _expect(first, "jq")
    _expect(last, "table", issued=3)
    (legacy,) = tool_coach.advise(prefix)
    assert (legacy.summary["issued"], legacy.summary["code"]) == (2, "columns")
    assert coach_feedback.hint(prefix[2]["tool_calls"][1], prefix[-2])


def test_delayed_reply_sees_earlier_parallel_and_pending_exact_requests_only():
    turns = [
        [_control("jq")],
        ["jq", _control("jq"), _control("jq", expr=".spec.private-value")],
        [_control("jq"), _control("table")],
    ]
    system, user, a, done, b, changed, parallel, delayed, c, other, pending = _prefix(*turns)
    # Match by the parsed object even when a request is still in flight.
    fn = c["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps(dict(reversed(json.loads(fn["arguments"]).items())), indent=2)
    prefix = [system, user, a, done, b, changed, parallel, c, other]
    assert _advise(prefix) == ()
    (item,) = _advise([*prefix, delayed])
    _expect(item, "jq", issued=2, turn=2, visible=4, matches=(1, 3, 5))
    # A failed control still went out. It cannot establish a successful recovery.
    pending["status"] = "error"
    assert _advise([*prefix, delayed, pending]) == (item,)


def test_next_action_never_rewrites_an_earlier_preview_or_repeats_an_old_error():
    prefix = _prefix(["table"], [_control("table")], ["table"])
    (old,) = _advise(prefix[:4])
    _expect(old, "table")
    assert _advise(prefix[:5]) == _advise(prefix[:6]) == ()
    (new,) = _advise(prefix)
    _expect(new, "table", issued=3, turn=3, visible=4, matches=(2,))
    prefix[4]["tool_calls"][0]["function"]["arguments"] = PRIVATE
    assert _advise(prefix[:4]) == (old,)
    (changed,) = _advise(prefix)
    _expect(changed, "table", issued=3, turn=3, visible=4)


def test_different_projection_target_selector_or_other_tool_cannot_suppress_preview():
    prefix = _prefix(
        [
            _control("jq", expr=".spec.private-value"),
            _control("jq", namespace="private-other"),
            _control("jq", kind="services"),
            _control("jq", label_selector="app=private-other"),
            _control("table", filter_pattern=None, label_selector=_LABEL),
            "jq",
        ]
    )
    (item,) = _advise(prefix)
    _expect(item, "jq", issued=6)


def test_duplicate_broken_arguments_are_not_an_already_issued_correction():
    prefix = _prefix(["table", "table"])
    first, second = _advise(prefix)
    _expect(first, "table")
    _expect(second, "table", issued=2)


def test_duplicate_json_keys_in_a_pending_request_cannot_prove_an_exact_match():
    prefix = _prefix(["jq", _control("jq")])
    fn = prefix[2]["tool_calls"][1]["function"]
    fn["arguments"] = fn["arguments"].replace("{", '{"namespace":"private-other",', 1)
    (item,) = _advise([*prefix[:3], prefix[-1]])
    _expect(item, "jq")


@pytest.mark.parametrize("role", ["user", "developer", "system", "assistant"])
def test_any_non_tool_message_closes_the_group(role):
    prefix = _prefix(["jq"])
    assert _advise([*prefix, {"role": role, "content": PRIVATE}]) == ()


def test_broken_chronology_invalidates_the_whole_prefix():
    system, user, a, first, b, second = _prefix(["table"], ["jq"])
    for messages in (
        [system, user, first, a, b, second],
        [system, user, a, first, a, b, second],
        [system, user, a, first, b, first, second],
        [system, user, a, {**first, "tool_call_id": "private-unknown"}, b, second],
    ):
        assert _advise(messages) == ()


@pytest.mark.parametrize(
    "patch",
    [
        {"status": "error"},
        {"return_code": False},
        {"error": PRIVATE},
        {"result": {"status": "success"}},
        {"params": {}},
        {"images": [PRIVATE]},
        {"tool_name": "private-other"},
        {"tool_coach_hint": PRIVATE},
    ],
)
def test_conflicting_reply_only_suppresses_its_own_suggestion(patch):
    prefix = _prefix(["jq", "table"])
    prefix[-1].update(patch)
    (item,) = _advise(prefix)
    _expect(item, "table", issued=2)


def test_wrong_header_nonempty_resource_and_missing_values_are_not_quote_errors():
    prefix = _prefix(["jq"])
    reply = prefix[-1]
    for content in (
        reply["content"].replace(reply["tool_call_id"], "private-wrong-id"),
        reply["content"].replace(KIND, KIND + " 'private-resource'."),
        reply["content"].replace('"total_items_processed": 0', '"total_items_processed": 1'),
    ):
        assert content != reply["content"]
        assert _advise([*prefix[:-1], {**reply, "content": content}]) == ()
    prefix[2]["tool_calls"][0]["function"]["arguments"] = broken("jq", value="")
    assert _advise(prefix) == ()
