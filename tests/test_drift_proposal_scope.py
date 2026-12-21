"""Public same-target pairs. First comparable batch is chosen without reading the reply."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata_rows import _ROW, _origin, _page
from test_drift_proposal_matches import _fixed, _log
from test_log_arguments import FIXED
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from scripts import drift_proposal_scope as scope


def _peer(history):
    before = deepcopy(history)
    (row,) = scope.inspect(history)
    assert history == before and all(
        s not in repr(row) for s in (SECRET, "private", "boutique", "2025-", "metadata.")
    )
    return row


@pytest.mark.parametrize(
    "alter", [{"namespace": "other"}, {"pod_name": "elsewhere"}, {"namespace": None}, {"namespace": "null"}]
)
def test_same_tool_not_same_target(alter):
    h = _log([result(params=FIXED | alter)])
    r = _peer(h)
    assert r["same_tool_later"] and r["peers"] == []


def test_earliest_turn_with_matching_target_keeps_all_siblings_even_when_replies_are_reversed():
    h = _log(
        [result(params=FIXED | {"pod_name": "other"})],
        [result(params=FIXED | {"filter": "other"}), result(params=FIXED | {"start_time": None})],
        [_fixed()],
    )
    row = _peer(h)
    assert [item["issued"] for item in row["peers"]] == [3, 4]
    assert [item["changed"] for item in row["peers"]] == [["filter"], ["start_time"]]
    assert all(item["turn"] == 3 and item["cleared"] for item in row["peers"])
    total = scope.summarize([row])
    assert total["candidate_different"] == 2 and total["comparisons"] == total["distinct_requests"] == 2
    assert total["multiple"] == 1 and not total["next_batch"]


def test_unknown_parameter_names_do_not_leak_or_get_skipped_for_a_later_match():
    h = _log([result(params=FIXED | {"private-key": "private-value"})], [_fixed()])
    (peer,) = _peer(h)["peers"]
    assert peer["turn"] == 2 and peer["state"] == "unresolved" and peer["candidate"] == "unknown_keys"


def test_optional_null_omission_is_kept_visible():
    assert FIXED["exclude_filter"] is None
    h = _log([result(params={k: v for k, v in FIXED.items() if k != "exclude_filter"})])
    (peer,) = _peer(h)["peers"]
    assert peer["presence"] == ["exclude_filter"] and not peer["changes"]
    assert peer["candidate"] == "different"


def test_same_query_kind_other_namespace_or_ambiguous_kind_is_not_enough():
    for edit in ({"kind": "other"}, {"namespace": "another"}, {"kind": "ReplicaSets"}):
        h = _raw([_origin()], [_page([_ROW])])["messages"]
        fn = h[4]["tool_calls"][0]["function"]
        fn["arguments"] = json.dumps(json.loads(fn["arguments"]) | edit)
        assert _peer(h)["peers"] == []


def test_unchanged_bad_projection_and_switch_are_not_equivalent_to_a_proven_repair():
    h = _raw([_origin(pattern="private")], [_origin(pattern="private"), _page([_ROW])])["messages"]
    left, right = _peer(h)["peers"]
    assert left["turn"] == right["turn"] == 2
    assert not left["switch"] and not left["cleared"]
    assert right["switch"] and right["cleared"] and "row_filter" in right["confirm"]
    assert right["candidate"] == "no_same_tool"


def test_same_replacement_order_uses_the_original_slot_and_can_be_compared_before_reply():
    h = _log([_fixed()])
    h[4]["tool_calls"][0]["function"]["arguments"] = json.dumps(dict(reversed(list(FIXED.items()))))
    current = _peer(h[:5])
    assert current == _peer(h)
    (only,) = current["peers"]
    assert only["candidate"] == "exact" and only["cleared"] and not only["peers_changed"]
    assert not only["changes"] and not only["confirm"]


def test_origin_cannot_cross_a_missing_receipt():
    h = _log([_fixed()])
    with pytest.raises(ValueError):
        scope.inspect(h[:3] + h[4:])


def test_later_is_about_the_origin_and_keeps_all_first_comparable_peers():
    h = _log([_fixed()], [_fixed(), result(params=FIXED | {"limit": 9})], [_fixed()])
    h[4]["tool_calls"][0]["function"]["arguments"] = h[2]["tool_calls"][0]["function"]["arguments"]
    before = deepcopy(h)
    assert scope.inspect(h[:3], later=True) == []
    assert scope.inspect(h[:5], later=True)[0]["peers"] == []
    (first,) = scope.inspect(h)
    (later,) = scope.inspect(h, later=True)
    assert later == scope.inspect(h[:7], later=True)[0]
    assert first["issued"] == 1 and later["issued"] == 2
    assert [(p["issued"], p["candidate"]) for p in later["peers"]] == [(3, "exact"), (4, "different")]
    assert scope.summarize([later])["distinct_requests"] == 2
    assert h == before and SECRET not in repr(later)


def test_a_later_origin_without_a_comparable_target_is_not_dropped():
    h = _log([_fixed()], [result(params=FIXED | {"pod_name": "unrelated"})])
    h[4]["tool_calls"][0]["function"]["arguments"] = h[2]["tool_calls"][0]["function"]["arguments"]
    (row,) = scope.inspect(h, later=True)
    assert row["issued"] == 2 and row["same_tool_later"] and not row["peers"]
    with pytest.raises(ValueError):
        scope.inspect(h, later=1)
    with pytest.raises(ValueError):
        scope.inspect(h[:3] + h[4:], later=True)
