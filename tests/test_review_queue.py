"""Synthetic controls for a local queue, before any verdict or filename is available."""

import json
from copy import deepcopy

import pytest
from test_coach_experiment import KEY, MODE, _plain, tagged
from test_coach_log_receipts import V2, _parts
from test_diagnosis_draft import SUFFIX, answer, broken, early, example
from test_query_arguments_history import _control, _history
from test_trajectory_cost import SECRET

from scripts import review_queue


def _freeze(raw, group):
    before = deepcopy(raw)
    row = review_queue.freeze(raw)
    assert before == raw
    assert row["group"] == group
    assert row["priority"] is (group in ("syntax", "tools"))
    assert isinstance(row["hints"], list)
    for hint in row["hints"]:
        assert type(hint["confirmed"]) is bool
        assert bool(hint["advice"]) is hint["confirmed"]
    if group != "syntax":
        assert row["syntax"] is None
    text = json.dumps(row, ensure_ascii=False, allow_nan=False)
    for token in (
        SECRET,
        "private-id",
        "private-damage",
        "tool_call_metadata=",
        "tool_call_id",
        "段落保留",
        "外文引号",
        "CrashLoopBackOff",
        "app=my-demo",
        "shippingservice-x",
        ".metadata.name",
        ".endpoints[]",
    ):
        assert token not in text
    return row


def _report(text):
    raw = _history([_control("table")])
    raw["finish_reason"] = "stop"
    raw["result"] = raw["messages"][-1]["content"] = text
    return raw


@pytest.mark.parametrize(
    "text,kind,ambiguous",
    [
        (answer(broken()), "embedded_quotes", True),
        (answer(early()), "early_close", False),
        (answer(early()) + "\n" + SUFFIX, "early_close", False),
    ],
)
def test_only_reversible_syntax_enters_the_priority_queue(text, kind, ambiguous):
    row = _freeze(_report(text), "syntax")
    assert row["syntax"]["kind"] == kind and row["syntax"]["ambiguous"] is ambiguous
    assert row["syntax"]["trailing_markers"] is text.endswith(SUFFIX)
    assert not row["hints"]


@pytest.mark.parametrize(
    "text,group",
    [
        ("private-damage", "malformed"),
        (answer(broken({"root_causes": []})[:-1]), "malformed"),
        (answer(json.dumps(example())) + "\nprivate-damage", "nonfinal"),
        (answer(json.dumps(example())), "none"),
    ],
)
def test_unsalvageable_trailing_and_clean_reports_remain_distinct(text, group):
    assert not _freeze(_report(text), group)["hints"]


@pytest.mark.parametrize(
    "damage",
    [
        lambda r: r.update(record_only=True),
        lambda r: r.update(num_compactions=1),
        lambda r: r.update(num_compactions=False),
        lambda r: r.update(num_llm_calls=float(r["num_llm_calls"])),
        lambda r: r.update(num_llm_calls=r["num_llm_calls"] + 1),
        lambda r: r.update(finish_reason="length"),
        lambda r: r.update(error="private-damage"),
        lambda r: r["messages"].pop(3),
        lambda r: r["messages"][-1].update(content="private-damage"),
        lambda r: r["tool_calls"][0].update(tool_call_id="private-damage"),
        lambda r: r.update(conversation_history=r["messages"][:-1]),
    ],
)
@pytest.mark.parametrize("source", [_plain, lambda: _report(answer(early()))])
def test_incomplete_runs_never_receive_priority_even_if_the_content_is_repairable(source, damage):
    raw = source()
    damage(raw)
    assert not _freeze(raw, "invalid")["hints"]


@pytest.mark.parametrize("mode", [MODE, V2])
def test_verified_experiment_arms_do_not_reenter_the_unassisted_control(mode):
    raw = tagged() | {KEY: mode}
    assert not _freeze(raw, "feedback")["hints"]
    unexposed = _history([_control("table")]) | {KEY: mode}
    assert not _freeze(unexposed, "feedback")["hints"]


def test_parallel_hints_use_issued_order_for_identity_and_archive_order_for_local_links():
    raw = _plain()
    raw["tool_calls"].reverse()
    rows = _freeze(raw, "tools")["hints"]
    assert sorted((h["issued"], h["call"], h["code"]) for h in rows) == [
        (1, 4, "columns"),
        (2, 3, "jq_index"),
        (3, 2, "log_unquoted"),
    ]
    assert all(h["turn"] == 1 and h["visible_from"] == 2 for h in rows)
    assert all(h["confirmed"] and h["action"] == "preview" for h in rows)


def test_delayed_argument_hint_is_attached_to_the_first_decision_after_arrival():
    raw = _history(["jq"], [_control("table")])
    messages = raw["messages"]
    messages.insert(-1, messages.pop(3))
    (hint,) = _freeze(raw, "tools")["hints"]
    assert hint["code"] == "query_unquoted" and hint["confirmed"]
    assert (hint["issued"], hint["turn"], hint["visible_from"]) == (1, 1, 3)


@pytest.mark.parametrize(
    "part,key",
    [
        ("request", "tool_call_id"),
        ("function", "tool_name"),
        ("reply", "params"),
        ("client", "params"),
        ("result", "name"),
        ("result", "role"),
    ],
)
def test_visible_advice_does_not_override_a_conflicting_v2_receipt(part, key):
    raw = _plain()
    _parts(raw)[part][key] = "private-damage"
    hints = _freeze(raw, "unverified")["hints"]
    assert {h["issued"]: h["confirmed"] for h in hints} == {1: True, 2: True, 3: False}


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_changed_archive_body_cannot_establish_a_visible_argument_warning(kind):
    raw = _history([kind])
    raw["tool_calls"][0]["result"]["data"] = "{}"
    (hint,) = _freeze(raw, "unverified")["hints"]
    assert hint["code"] == "query_unquoted" and not hint["confirmed"]


def test_no_keyword_screen_or_prior_verdict_can_change_the_queue():
    raw = _plain()
    before = _freeze(raw, "tools")
    for flag in (True, False, None):
        updated = raw | {"auto_correct": flag, "passed": flag, "question": "private-damage"}
        assert _freeze(updated, "tools") == before


def test_conflicting_experiment_receipts_are_never_misread_as_controls():
    raw = tagged() | {KEY: V2}
    _parts(raw)["result"]["role"] = "private-damage"
    assert not _freeze(raw, "invalid")["hints"]
    del raw[KEY]
    assert not _freeze(raw, "invalid")["hints"]


def test_a_syntax_draft_and_an_independent_tool_error_do_not_cancel_each_other():
    raw = _plain()
    raw["finish_reason"] = "stop"
    raw["result"] = raw["messages"][-1]["content"] = answer(early())
    row = _freeze(raw, "syntax")
    assert row["report"] == "malformed" and row["tools"] == "tool_only"
    assert len(row["hints"]) == 3 and row["syntax"]["kind"] == "early_close"
