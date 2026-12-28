"""Keep projected evidence, visibility and the hypothetical capacity calculation separate."""

from collections import Counter

import previous_capacity_replay as replay
import pytest


@pytest.mark.parametrize(
    "available,shown,limit,expected",
    [
        (3, 2, 2, "omitting"),
        (2, 2, 2, "exact"),
        (1, 1, 2, "open"),
        (0, 0, 2, "empty"),
        (2, 2, None, "no_positive_cap"),
        (2, 2, 0, "no_positive_cap"),
    ],
)
def test_capacity(available, shown, limit, expected):
    assert (
        replay.capacity({"losses": {}, "shown": shown, "available": available}, limit)
        == expected
    )


@pytest.mark.parametrize("limit", [True, False, "2", 1.0, -1, 3])
def test_malformed_or_unexplained_count(limit):
    with pytest.raises(ValueError):
        replay.capacity({"losses": {}, "shown": 2, "available": 4}, limit)


@pytest.mark.parametrize("state", ["error", "unverified"])
def test_do_not_treat_missing_as_empty(state):
    assert replay.capacity({"state": state}, None) == state


@pytest.mark.parametrize(
    "ns,pod,turn,expected",
    [
        ("a", "web-1", 3, set()),
        ("a", "web-1", 4, {"prior_last_field"}),
        ("a", "web-1", 6, {"prior_last_field", "prior_positive"}),
        ("b", "web-1", 7, set()),
        ("a", "web", 8, set()),
        ("a", "web-2", 9, set()),
    ],
)
def test_use_first_visible_turn_and_exact_name(ns, pod, turn, expected):
    seen = {("a", "web-1"): {"last_field": 4, "positive": 6}}
    assert replay.prior(seen, {"namespace": ns, "pod_name": pod}, turn) == expected


def test_only_known_restart_aliases_and_array_values():
    stats = Counter()
    assert replay.jq_flags(
        {"lastState": [{}, {}], "r": 5, "restarts": [0, 0]}, "", stats
    ) == {"last_field"}
    assert replay.jq_flags(
        {"restarts": [{"r": 0}, {"r": 3}]}, "{r: .restartCount}", stats
    ) == {"positive"}
    assert replay.jq_flags(
        {"containerStatuses": [{"lastState": {"terminated": {}}}]}, "", stats
    ) == {"last_field", "last_value"}
    assert stats["jq_counts"] == 4


def test_init_termination_is_not_a_previous_regular_exit():
    stats = Counter()
    assert not replay.jq_flags(
        {"statuses": [{"state": {"terminated": {"exitCode": 0}}, "restartCount": 0}]},
        ".status.initContainerStatuses[]",
        stats,
    )
    assert stats == {"init_counts": 1}


@pytest.mark.parametrize(
    "row", [{"lastState": None}, {"restartCount": False}, {"restarts": [{"r": 1}]}]
)
def test_reject_unrecognized_projections(row):
    with pytest.raises(ValueError):
        replay.jq_flags(row, "", Counter())


@pytest.mark.parametrize(
    "text,positive",
    [
        ("map[],map[]", False),
        ("<none>", False),
        ("<none>,OOMKilled", True),
        ("0", True),
    ],
)
def test_table_projection_uses_path_not_heading(text, positive):
    scope = {"namespace": "a", "field_selector": None, "label_selector": None}
    params = {
        **scope,
        "kind": "pods",
        "columns": "P:.metadata.name,X:.status.containerStatuses[*].lastState",
        "filter_pattern": None,
    }
    data = {
        "scope": scope,
        "header": "P X",
        "count": 1,
        "rows": ["web-1 " + text],
        "notes": [],
        "stderr": None,
    }
    expected = {"last_field", "last_value"} if positive else {"last_field"}
    assert list(replay.table_flags(params, data, Counter())) == [("web-1", expected)]
    data["rows"] = ["web-1 too wide"]
    with pytest.raises(ValueError):
        list(replay.table_flags(params, data, Counter()))
