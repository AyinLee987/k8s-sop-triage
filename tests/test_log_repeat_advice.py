"""A prior reply can trigger a check even if its log page was not empty."""

import json
from copy import deepcopy

import pytest
from test_log_stages import ARGS
from test_table_dispatch import _prefix
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import dispatch_comparison
from triage import dispatch_draft, dispatch_review, log_retry


def _log(**changes):
    return result(params={**ARGS, **changes})


def _review(prefix):
    before = deepcopy(prefix)
    assert not dispatch_review.plan(prefix).items
    view = dispatch_review.plan(prefix, static_checks=True)
    assert view.state == "ready"
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"
    assert prefix == before
    assert ARGS["pod_name"] not in repr(view) and ARGS["filter"] not in repr(view)
    return view.items


@pytest.mark.parametrize("reverse", [False, True])
def test_only_completed_prior_turns_can_supply_exact_lookback_evidence(reverse):
    prefix = _prefix([_log(), _log()], [result(name="other")], [_log()])
    assert not _review(_prefix([_log(), _log()]))
    if reverse:
        prefix[3], prefix[4] = prefix[4], prefix[3]
    fn = prefix[-1]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps(ARGS, sort_keys=True)
    (note,) = _review(prefix)
    assert (
        note.summary["category"] == "log_repeat"
        and note.summary["reason"] == "same_parameters"
    )
    assert note.summary["issued"] == 4 and note.summary["prior"] == [2]
    assert note.summary["action"] == "verify" and note.params is None
    assert "可能" in note.summary["advice"] and "相对时间" in note.summary["advice"]


@pytest.mark.parametrize(
    "changed",
    [
        {"pod_name": "frontend-other"},
        {"namespace": "other"},
        {"start_time": "-61"},
        {"end_time": "2025-01-01T00:00:00Z"},
        {"limit": ARGS["limit"] + 1},
        {"limit": True},
        {"filter": "different"},
        {"exclude_filter": "denied"},
        {"unknown": 0},
    ],
)
def test_each_field_is_significant(changed):
    assert not _review(_prefix([_log()], [_log(**changed)]))


@pytest.mark.parametrize(
    "issue", ["missing_field", "status", "wrong_echo", "blank", "tool"]
)
def test_do_not_assume_defaults_or_reuse_unverified_echoes(issue):
    earlier = _log()
    if issue == "missing_field":
        del earlier["result"]["params"]["exclude_filter"]
    elif issue == "tool":
        earlier["tool_name"] = "other"
    prefix = _prefix([earlier], [_log()])
    if issue == "wrong_echo":
        prefix[3]["content"] = prefix[3]["content"].replace(ARGS["pod_name"], "another")
    elif issue == "blank":
        prefix[3]["content"] = ""
    elif issue == "status":
        prefix[3]["status"] = "error"
    assert not _review(prefix)


def _pair(refused):
    text = log_retry.REPEAT_TEXT + ":\n\n"
    raw = _raw(
        [_log()],
        [result(params=ARGS, status="error" if refused else "success", body=text)],
    )
    if refused:
        raw["tool_calls"][-1]["result"].update(data=None, error=log_retry.REPEAT_TEXT)
    raw["tool_calls"].reverse()
    return raw


@pytest.mark.parametrize("refused", [False, True])
def test_identical_visible_text_alone_does_not_prove_refusal(refused):
    raw = _pair(refused)
    assert _pair(True)["messages"] == _pair(False)["messages"]
    (row,) = dispatch_comparison.audit(raw, static_checks=True)["rows"]
    assert row["before"] == "log_repeat" and row["call"] == 1 and row["issued"] == 2
    assert row["status"] == ("error" if refused else "success")


@pytest.mark.parametrize("key", ["params", "data", "error", "prior_body", "prior_id"])
def test_audit_binds_both_receipts_and_the_guard_error(key):
    raw = _pair(True)
    now, old = raw["tool_calls"]
    if key == "params":
        now["result"]["params"]["limit"] = True
    elif key == "data":
        now["result"]["data"] = "another"
    elif key == "error":
        now["result"]["error"] = "unrelated"
    elif key == "prior_body":
        old["result"]["data"] = "another"
    else:
        old["result"]["tool_call_id"] = "different"
    with pytest.raises(ValueError):
        dispatch_comparison.audit(raw, static_checks=True)
