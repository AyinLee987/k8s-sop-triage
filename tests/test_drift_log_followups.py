"""Which visible actions actually revisit the same request? No log reads or model calls."""

import json
from copy import deepcopy

import pytest
from test_drift_log_citations import _pair
from test_drift_route_checks import _messages
from test_route_counts import END, POD, START, success

from scripts import drift_log_followups as audit
from triage import decision_log_limits


def _read(i, t, *, new=None, counts=None):
    args = success()[1]
    args.update(limit=5)
    return audit.Read(i, t, {**args, **(new or {})}, counts)


def _page(i=1):
    return _read(i, 1, counts={"shown": 5, "available": 85, "matched": 101})


@pytest.mark.parametrize(
    "new,kind",
    [
        ({"limit": 6}, "larger_short"),
        ({"limit": 84}, "larger_short"),
        ({"limit": 85}, "larger_enough"),
        ({"limit": 101}, "larger_enough"),
        ({"limit": None}, "no_limit"),
        ({"limit": True}, "same_name_unknown"),
        ({"limit": 2}, "smaller"),
        ({}, "repeat"),
        ({"end_time": "null", "limit": 200}, "changed_window"),
        ({"start_time": None, "filter": "alt", "limit": 200}, "changed_window"),
        ({"filter": "other", "limit": 200}, "changed_filter"),
        ({"exclude_filter": "warn"}, "changed_filter"),
        ({"namespace": "other"}, "other_log"),
        ({"pod_name": "other"}, "other_log"),
        ({"extra": False}, "same_name_unknown"),
        ({"pod_name": None}, "unknown_log"),
    ],
)
def test_classify_raw_changes_before_comparing_numeric_limits(new, kind):
    assert audit._classify(_page(), _read(2, 2, new=new)) == kind


def test_omitted_null_and_undecodable_arguments_are_not_same_query():
    r = _read(2, 2, new={"limit": 85})
    del r.args["exclude_filter"]
    assert audit._classify(_page(), r) == "default_only"
    assert audit._classify(_page(), audit.Read(3, 2, None, None)) == "unknown_log"


def test_two_earlier_pages_can_share_one_future_read_but_not_see_it_early():
    reads = {
        1: _page(),
        2: _page(2),
        3: _read(3, 1, new={"limit": 90}),
        4: _read(4, 2, new={"filter": "other", "limit": 90}),
        5: _read(5, 3, new={"limit": 85}),
    }
    data = audit._summary(3, reads)
    early = data["all_next"]
    assert early["pages"] == early["closest_changed_filter"] == early["with_same_name"] == 2
    assert early["source_batches"] == early["log_calls"] == early["same_name_calls"] == 1
    assert early["larger_calls"] == early["with_larger"] == 0
    late = data["all_later_inclusive"]
    assert late["with_larger"] == late["closest_larger_enough"] == late["any_later_page_unverified"] == 2
    assert late["larger_calls"] == 1 and late["any_changed_filter"] == 2
    assert data["at_100_next"] == early
    assert audit._summary(2, dict(list(reads.items())[:4]))["all_next"] == early


def test_untruncated_reply_does_not_prove_that_original_lines_were_recovered():
    p = _page()
    retry = _read(2, 2, new={"limit": 85}, counts={"matched": 22, "available": 20, "shown": 20})
    third = _read(3, 2, new={"limit": 100}, counts={"matched": 151, "available": 145, "shown": 100})
    r = audit._summary(2, {1: p, 2: retry, 3: third})["all_next"]
    assert r["any_later_page_full"] == r["any_later_page_partial"] == 1
    assert r["larger_calls"] == 2 and r["with_larger"] == 1
    assert r["closest_next_answer"] == 1


def test_reversed_arrivals_and_equal_or_fully_displayed_peers_do_not_redefine_the_cohort():
    for matched, available in ((21, 21), (6, 1), (1, 1)):
        rows = _pair(
            success(matched=101, available=85), success(three=True, matched=matched, available=available)
        )
        before = deepcopy(rows)
        t, reads = audit._inventory(rows)
        assert (t, reads) == audit._inventory(audit._reverse(rows))
        assert before == rows and reads[2].counts["available"] == available
        report = audit._summary(t, reads)
        assert report["columns"]["gained_peer"] == 1
        assert report["columns"]["strict_pairs"] == 0 and report["columns"]["possible_pairs"] == 1
        assert report["all_next"]["closest_next_answer"] == 1
        assert len(decision_log_limits.review(rows)["pages"]) == 1
        assert all(v not in json.dumps(report) for v in (START, END, POD, "private"))
        rows[1]["content"] = rows[1]["content"][:-60]
        assert audit._summary(*audit._inventory(rows))["columns"]["possible_pairs"] == 0


def test_exact_same_filter_and_cross_batch_are_not_an_extra_table_column():
    both = success(matched=101, available=85)
    rows = _pair(both, both)
    assert audit._summary(*audit._inventory(rows))["columns"]["possible_pairs"] == 0
    rows = _messages(both, success(three=True, matched=101, available=85))[:-1]
    summary = audit._summary(*audit._inventory(rows))
    assert summary["columns"]["possible_pairs"] == 0
    assert summary["all_next"]["closest_changed_filter"] == 1
    assert summary["all_next"]["closest_next_answer"] == 1
    with pytest.raises(ValueError):
        audit._inventory(rows[:-1])
