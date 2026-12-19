"""Controls for observation time versus the position of the request."""

from copy import deepcopy

import pytest
from test_drift_error_scope import _ERROR, _time
from test_endpoint_query import BAD_IP, IP, query
from test_query_comparison import DENIED, entry
from test_tool_localization_query import _raw

from scripts import drift_failure_triggers as triggers


def _finding(turn, issued, reply=False):
    return {
        "turn": turn,
        "issued": issued,
        "kind": "address_index" if reply else "metadata_path",
        "verified_by": "reply" if reply else "draft",
        "verified_from": turn + int(reply),
    }


def _error(turn, issued):
    return {"turn": turn, "issued": issued, "visible_from": turn + 1, "category": "denied"}


def test_first_request_can_be_silent_and_the_next_failure_too_late():
    first = _finding(1, 1)
    data = triggers._compare([first], [_error(3, 4)], 4)
    assert data["issue_before_request"] == data["later"] == data["later_at_handoff"] == 1
    assert data["lag_from_completion_2"] == data["lag_from_evidence_3"] == 1
    assert data["first_without_failure_metadata_path"] and not data["first_with_own_failure"]
    assert not data["at_completion"]


def test_error_at_start_of_a_decision_cannot_look_at_that_decisions_draft():
    item = _finding(2, 2)
    data = triggers._compare([item], [_error(1, 1)], 3)
    assert data["issue_after_request"] == data["only_earlier"] == 1
    assert not data["reachable"]
    later = triggers._compare([item], [_error(1, 1), _error(2, 2)], 3)
    assert later["issue_after_request"] == later["at_completion"] == 1
    assert later["first_with_own_failure"] == 1 and not later["first_in_first_failure"]


def test_ties_can_require_an_extra_step_to_verify_and_share_only_one_request():
    items = [_finding(1, 2, True), _finding(1, 1)]
    data = triggers._compare(items, [_error(1, 2)], 3)
    assert data["partial_overlap"] == data["first_in_first_failure"] == 1
    assert not data["first_all_in_failure"]
    assert data["lag_from_completion_0"] == data["lag_from_evidence_0"] == 1
    other = triggers._compare(items, [_error(1, 3)], 3)
    assert other["different_actions_same_turn"] == 1 and not other["first_with_own_failure"]
    assert other["at_completion"] == 1 and not other["same_requests"]


def test_no_error_no_issue_and_answer_not_in_tool_denominator():
    assert triggers._compare([], [], 2)["neither"] == 1
    assert triggers._compare([{"issued": None}], [_error(1, 2)], 2)["error_only"] == 1
    data = triggers._compare([_finding(1, 2)], [], 2)
    assert data["issue_only"] == data["no_error"] == 1 and not data["reachable"]


def test_real_parsers_align_by_identity_and_distinguish_extra_denial():
    raw = _raw([_time(), query(IP, err=BAD_IP), entry(error=DENIED)], [_time()])
    for i in (0, 3):
        raw["tool_calls"][i]["result"].update(error=_ERROR, data=None)
    h, archive = raw["messages"], raw["tool_calls"]
    old = deepcopy(raw)
    data = triggers.audit(h, archive)
    assert raw == old
    h[3:6] = reversed(h[3:6])
    assert triggers.audit(h, archive[::-1]) == data
    both, client = data["all"], data["client"]
    assert both["partial_overlap"] == both["first_failure_denied"] == 1
    assert both["first_in_first_failure"] == both["first_actions"] == 2
    assert both["first_all_in_failure"] == both["denied_without_finding"] == 1
    assert not client["first_all_in_failure"]
    assert client["first_in_first_failure"] == client["partial_overlap"] == 1
    assert not any(s in repr(data) for s in ("tool_call_id", "namespace", DENIED, _ERROR))
    archive[0]["result"]["error"] = "changed"
    with pytest.raises(ValueError):
        triggers.audit(h, archive)


def test_denial_alone_does_not_locate_an_agent_mistake():
    raw = _raw([entry(error=DENIED)])
    data = triggers.audit(raw["messages"], raw["tool_calls"])
    assert data["all"]["error_only"] and data["client"]["neither"]
    assert not data["all"]["reachable"]


def test_unambiguous_reply_matches_without_late_warning():
    raw = _raw([query(IP, err=BAD_IP)])
    data = triggers.audit(raw["messages"], raw["tool_calls"])["all"]
    assert data["same_requests"] == data["lag_from_evidence_0"] == data["at_handoff"] == 1
    assert not data["later_at_handoff"]


@pytest.mark.parametrize(
    "errors",
    [
        [_error(1, 1)] * 2,
        [_error(2, 1)],
        [{**_error(1, 1), "visible_from": 3}],
    ],
)
def test_reject_duplicate_or_inconsistent_coordinates(errors):
    with pytest.raises(ValueError):
        triggers._compare([_finding(1, 1)], errors, 3)
