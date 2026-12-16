"""Synthetic v1 and v2 coach receipts. No experiment runner, grade files or external traffic."""

from copy import deepcopy

import pytest
from test_coach_experiment import COUNT, KEY, MODE, _empty_kind, _plain, tagged
from test_coach_feedback import _tag
from test_coach_grading import _SCENARIO, _row
from test_query_arguments import broken
from test_query_arguments_history import _control, _history, _messages
from test_table_columns import _service

from triage import coach_experiment as verify
from triage import coach_feedback as feedback
from triage import grading_feedback as grading
from triage import holmes_io, tool_evidence

V2 = "tool-errors-v2"


def tagged_v2(*turns):
    """Apply a per-call model header while keeping the matching client receipt untouched."""
    raw = _history(*(turns or (["jq"],)))
    raw[KEY] = V2
    for i in range(len(raw["tool_calls"])):
        request, reply = _messages(raw, i)
        if note := feedback.hint(request, reply, mode=V2):
            reply.update(_tag(reply, note))
    return raw


def _reject(raw):
    before = deepcopy(raw)
    error, count = verify.check(raw, raw[KEY])
    assert error and count is None
    with pytest.raises(ValueError):
        grading.verified_assignment(raw)
    assert raw == before


def test_two_query_quote_errors_and_a_v1_hint_restore_by_id_not_storage_order():
    assert feedback.MODE == MODE and feedback.ARGUMENT_MODE == V2
    turns = (["table", "jq", _service()], [_control("jq")])
    raw = tagged_v2(*turns)
    raw["tool_calls"].reverse()
    raw["conversation_history"] = deepcopy(raw["messages"])
    original = deepcopy(raw)
    expected = _history(*turns)["messages"]
    assert verify.evidence(raw, raw["messages"]) == holmes_io.evidence_history(raw) == expected
    assert verify.check(raw, V2) == (None, 3)
    assert grading.verified_assignment(raw) == {KEY: V2, COUNT: 3}
    assert raw == original


def test_existing_v1_log_table_and_jq_headers_are_shared_but_assignment_is_not():
    for mode in (MODE, V2):
        raw = tagged() | {KEY: mode}
        assert verify.check(raw, mode) == (None, 3)
        assert holmes_io.evidence_history(raw) == _plain()["messages"]
        assert grading.version(raw) == mode
        for other in (MODE, V2, None):
            if other != mode:
                error, count = verify.check(raw, other)
                assert error and count is None


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_identical_unquoted_query_is_eligible_for_a_hint_only_in_v2(kind):
    plain = _history([kind])
    assert verify.check(plain, None) == (None, None)
    old = plain | {KEY: MODE}
    assert verify.check(old, MODE) == (None, 0)
    assert holmes_io.evidence_history(old) == plain["messages"]
    new = tagged_v2([kind])
    assert verify.check(new, V2) == (None, 1)
    for forged in (new | {KEY: MODE}, old | {KEY: V2}):
        _reject(forged)
        assert holmes_io.evidence_history(forged)[3]["content"] == tool_evidence._META


@pytest.mark.parametrize("kind", ["table", "jq"])
@pytest.mark.parametrize("mode", [MODE, V2])
def test_an_unrepairable_empty_receipt_is_a_verified_zero_in_either_version(kind, mode):
    data = _empty_kind(kind) | {KEY: mode}
    before = deepcopy(data)
    assert verify.check(data, mode) == (None, 0)
    assert grading.verified_assignment(data) == {KEY: mode, COUNT: 0}
    assert holmes_io.evidence_history(data) == data["messages"]
    assert data == before


@pytest.mark.parametrize("part,patch", [("client", {"params": {}}), ("result", {"name": "other-tool"})])
def test_a_valid_v2_zero_also_needs_an_unambiguous_archived_empty_receipt(part, patch):
    raw = _empty_kind() | {KEY: V2}
    call = raw["tool_calls"][0]
    target = call if part == "client" else call["result"]
    target.update(patch)
    _reject(raw)


@pytest.mark.parametrize(
    "part,patch",
    [
        ("request", {"tool_call_id": "foreign"}),
        ("function", {"params": {}}),
        ("reply", {"result": {}}),
    ],
)
def test_a_competing_identity_or_payload_cannot_turn_a_missing_v2_hint_into_a_verified_zero(part, patch):
    data = _history(["jq"]) | {KEY: V2}
    _reject(data)
    request, reply = _messages(data, 0)
    target = {"request": request, "function": request["function"], "reply": reply}[part]
    target.update(patch)
    _reject(data)


@pytest.mark.parametrize("damage", ["missing", "other_field", "unrepairable", "parsed", "edited"])
def test_only_the_damaged_message_loses_its_body_when_an_empty_receipt_is_forged(damage):
    raw = tagged_v2(["table", "jq"])
    plain = _history(["table", "jq"])
    request, reply = _messages(raw, 0)
    _, untagged = _messages(plain, 0)
    if damage == "missing":
        reply.update(untagged)
    elif damage == "other_field":
        request["function"]["arguments"] = broken("table", "label_selector")
    elif damage == "unrepairable":
        request["function"]["arguments"] = '{"kind":'
    elif damage == "parsed":
        request["function"]["arguments"] = "{}"
    else:
        reply.update(_tag(untagged, "private-substitution"))
    _reject(raw)
    evidence = verify.evidence(raw, raw["messages"])
    assert evidence[3] == _messages(plain, 1)[1]
    assert evidence[4] == {**reply, "content": tool_evidence._META}


@pytest.mark.parametrize(
    "damage", ["params", "no_params", "body", "swap", "other_id", "other_result", "hint", "status"]
)
def test_archive_damage_disallows_exposure_but_does_not_rewrite_past_visible_replies(damage):
    raw = tagged_v2(["jq", "table"])
    first, second = raw["tool_calls"]
    result = first["result"]
    if damage == "params":
        result["params"] = {"kind": "pods"}
    elif damage == "no_params":
        del result["params"]
    elif damage == "body":
        result["data"] += " "
    elif damage == "swap":
        first["result"], second["result"] = second["result"], first["result"]
    elif damage == "other_id":
        result["tool_call_id"] = second["tool_call_id"]
    elif damage == "other_result":
        result["result"] = {}
    elif damage == "hint":
        first[feedback.KEY] = "private-note"
    else:
        result["status"] = "error"
    _reject(raw)
    assert holmes_io.evidence_history(raw) == _history(["jq", "table"])["messages"]


@pytest.mark.parametrize("mode,other", [(MODE, V2), (V2, MODE)])
def test_plan_index_and_private_key_must_bind_the_exact_version_even_at_zero(mode, other):
    row = _row(0) | {KEY: mode}
    plan = {"prompt": "auto", KEY: mode}
    raw = _empty_kind() | {KEY: mode}
    expected = {KEY: mode, COUNT: 0}
    verify.check_index(row, mode)
    grading.check_plan(plan, [row], True)
    assert grading.check_answer(raw, row, _SCENARIO) == expected
    assert grading.version(plan) == grading.version(row) == mode
    with pytest.raises(SystemExit):
        verify.check_index(row, other)
    with pytest.raises(ValueError):
        grading.check_plan(plan, [row, row | {KEY: other}], True)
    with pytest.raises(ValueError):
        grading.check_answer(raw, row | {KEY: other}, _SCENARIO)
    with pytest.raises(ValueError):
        grading.check_link(row, {**expected, KEY: other, "plan_known": True})


def test_v2_count_is_recomputed_even_when_an_index_claims_zero_or_the_model_claims_one():
    raw = tagged_v2()
    row = _row(1) | {KEY: V2}
    grading.check_plan({"prompt": "v4", KEY: V2}, [row], True)
    assert grading.check_answer(raw, row, _SCENARIO) == {KEY: V2, COUNT: 1}
    with pytest.raises(ValueError):
        grading.check_answer(raw, row | {COUNT: 0}, _SCENARIO)
    _reject(raw | {COUNT: 1})


def test_zero_calls_retain_the_v2_arm_and_still_require_a_completed_visible_answer():
    raw = tagged_v2()
    raw.update(messages=[raw["messages"][-1]], tool_calls=[], num_llm_calls=1)
    assert verify.check(raw, V2) == (None, 0)
    assert grading.check_answer(raw, _row(0) | {KEY: V2, "tool_calls": 0}, _SCENARIO) == {KEY: V2, COUNT: 0}
    del raw["messages"]
    _reject(raw)


def test_shared_marker_names_do_not_merge_versions_or_drop_zero_exposure_runs():
    links = {
        "ordinary": {},
        "old": {KEY: MODE, COUNT: 0},
        "new": {KEY: V2, COUNT: 0},
        "exposed": {KEY: V2, COUNT: 1},
    }
    groups = grading.groups(links)
    assert set(groups) == {grading.NONE, MODE, V2}
    assert set(groups[MODE]) == {"old"} and set(groups[V2]) == {"new", "exposed"}
    assert grading.exposure(groups[V2]) == {"verified_hints": 1, "runs_with_hints": 1}


@pytest.mark.parametrize("mode", ["tool-errors-v3", "tool-errors-v2 ", True, ["tool-errors-v2"]])
def test_unrecognized_assignment_never_defaults_to_the_old_policy(mode):
    _reject(_empty_kind() | {KEY: mode})
    row = _row(0) | {KEY: mode}
    with pytest.raises(SystemExit):
        verify.check_index(row, mode)
    with pytest.raises(ValueError):
        grading.version(row)
    with pytest.raises(ValueError):
        grading.check_plan({"prompt": "v4", KEY: mode}, [row], True)


@pytest.mark.parametrize(
    "patch", [{"cart_hint_count": 0}, {"endpoint_feedback_mode": "foreign"}, {"log_feedback_mode": None}]
)
def test_a_second_experiment_cannot_hide_in_an_unexposed_v2_answer(patch):
    _reject(_empty_kind() | {KEY: V2} | patch)
    row = _row(0) | {KEY: V2} | patch
    with pytest.raises(SystemExit):
        verify.check_index(row, V2)
    with pytest.raises(ValueError):
        grading.check_plan({"prompt": "v4", KEY: V2}, [row], True)
