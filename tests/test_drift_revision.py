"""Only synthetic unsigned alternatives. No tool, model or external history."""

import json
from copy import deepcopy

import drift_revision_replay
import pytest
from test_log_arguments import FIXED, broken
from test_log_filter_dispatch import _batch, _request
from test_log_filter_guard import CONFLICT
from test_table_columns import _service
from test_table_dispatch import _prefix

from triage import drift_revision


def test_frozen_log_alternatives_show_lost_fields_and_ambiguous_intent_separately():
    rows = drift_revision_replay.synthetic()
    by_item = {
        k: (v["changes"], v["confirm"])
        for k, v in rows.items()
        if k[:3] in {"1.3", "2.2", "3.1", "4.1", "4.2"}
    }
    assert by_item == {
        "1.3-A": ([], ["end_time"]),
        "1.3-B": (["start_time"], ["end_time"]),
        "2.2-A": ([], ["filter"]),
        "2.2-B": ([], ["filter"]),
        "3.1-A": ([], ["end_time"]),
        "3.1-B": ([], ["end_time"]),
        "4.1-A": (["filter"], []),
        "4.1-B": ([], []),
        "4.2-A": (["exclude_filter"], []),
        "4.2-B": (["filter", "exclude_filter"], []),
    }
    assert all(rows[k]["state"] == "compared" and not rows[k]["peer_delta"] for k in by_item)


def _fn(params):
    return {"name": "fetch_pod_logs", "arguments": json.dumps(params) if type(params) is dict else params}


def _review(raw, new):
    h = [_batch(_request(1, _fn(raw)["arguments"]))]
    before = deepcopy(h)
    out = drift_revision.compare(h, compacted=False, issued=1, replacement=_fn(new))
    assert h == before and all(
        k not in repr(out) for k in ("private", "timeout", "boutique", "tool_calls", "shippingservice")
    )
    return out


@pytest.mark.parametrize(
    "field,value",
    [
        ("namespace", "demo"),
        ("pod_name", "frontend-a"),
        ("filter", None),
        ("exclude_filter", "timeout"),
        ("start_time", "2025-01-01T00:00:05Z"),
        ("end_time", None),
        ("limit", 7),
    ],
)
def test_repaired_json_is_not_evidence_of_scope_preservation(field, value):
    result = _review(broken(), {**FIXED, field: value})
    assert result["before"] == ["invalid_arguments"] and not result["after"]
    assert result["state"] == "compared" and result["confirm"] == []
    assert [item["field"] for item in result["changes"]] == [field]


def test_missing_value_is_never_the_same_as_an_explicit_null():
    result = _review(broken(replacement=""), {**FIXED, "filter": None})
    assert result["confirm"] == ["filter"] and not result["changes"]
    assert _review(broken(), FIXED)["confirm"] == []
    for replacement in ("timeout", None):
        assert _review(broken(replacement=""), {**FIXED, "filter": replacement})["confirm"] == ["filter"]


def test_reformatted_correction_new_error_and_unknown_query():
    fixed = _review(broken(), json.dumps(FIXED, indent=2))
    assert fixed["state"] == "compared" and not fixed["changes"] and not fixed["after"]
    contradiction = _review(FIXED, CONFLICT)
    assert contradiction["after"] == ["empty_by_construction"]
    for bad in ("{", '{"limit":2,"limit":1}', {**FIXED, "limit": True}, {**FIXED, "unknown": "private"}):
        assert _review(FIXED, bad)["state"] == "unresolved"


def test_literal_end_and_a_changed_duration_are_separate():
    params = {**FIXED, "start_time": "-300", "end_time": "null"}
    checked = _review(params, {**params, "start_time": "-60", "end_time": None})
    assert checked["confirm"] == ["end_time"]
    assert checked["changes"] == [{"field": "start_time", "change": "changed"}]
    assert checked["before"] == ["literal_log_time"] and not checked["after"]


def test_only_bound_position_in_latest_draft_can_be_examined():
    h = _prefix([_service()], [_service()])
    h[-1] = _batch(_request(8, "{}", name="other"), _request(9, broken()))
    change = _fn(FIXED)
    checked = drift_revision.compare(h, compacted=False, issued=3, replacement=change)
    assert (checked["turn"], checked["issued"], checked["position"]) == (2, 3, 2)
    assert not checked["peers_changed"]
    for i in (True, 1, 0, -1, 4, "3"):
        assert drift_revision.compare(h, compacted=False, issued=i, replacement=change) == {
            "state": "invalid"
        }
    for fn in (
        {**change, "id": "private"},
        {**change, "approval_token": "private"},
        None,
        {},
        {**change, "arguments": FIXED},
    ):
        assert drift_revision.compare(h, compacted=False, issued=3, replacement=fn) == {"state": "invalid"}
    assert drift_revision.compare(h, compacted=True, issued=3, replacement=change) == {"state": "invalid"}
    h[-1]["approval_token"] = "private"
    assert drift_revision.compare(h, compacted=False, issued=3, replacement=change) == {"state": "invalid"}


def test_a_new_collision_that_blocks_a_peer_quote_is_visible():
    other = {**FIXED, "filter": "only-this"}
    h = [_batch(_request(1, json.dumps(other)), _request(2, broken()))]
    result = drift_revision.compare(h, compacted=False, issued=1, replacement=_fn(FIXED))
    assert result["peers_changed"] and not result["after"]
