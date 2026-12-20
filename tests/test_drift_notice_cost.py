"""Per-investigation first-notice replay. No real agent, model or archive needed."""

from copy import deepcopy
from itertools import combinations

import pytest
from test_drift_first_verified import _example
from test_endpoint_query import BAD_IP, IP, query
from test_query_comparison import DENIED, entry
from test_tool_localization_query import _raw

from scripts import drift_notice_cost as cost
from triage import drift_first_notice as notice


def _episode():
    return _raw([entry(error=DENIED)], [query(IP, err=BAD_IP), query(IP)], [query(IP, err=BAD_IP)])[
        "messages"
    ]


@pytest.mark.parametrize(
    "history", [_example()["messages"], _episode(), _raw([query(IP)], [query(IP)])["messages"]]
)
def test_all_subsequences_of_valid_boundaries_match_full_replay(history):
    original = deepcopy(history)
    ends = list(cost.boundaries(history))
    expected = {n: notice.review(history[:n], compacted=False) for n in ends}
    for length in range(1, len(ends) + 1):
        for path in combinations(ends, length):
            observer = notice.Cursor()
            for n in path:
                assert observer.review(history[:n], compacted=False) == expected[n]
    assert history == original


def test_no_new_interrupt_on_same_prefix_or_after_late_tie():
    h = _example()["messages"]
    reader = notice.Cursor()
    first = reader.review(h[:2], compacted=False)
    assert first["state"] == "first" and first["items"] == [{"issued": 2, "kind": "metadata_path"}]
    first["items"][0]["issued"] = 99
    first["state"] = "private"
    for prefix in (h[:2], h[:-1], h):
        result = reader.review(prefix, compacted=False)
        assert result["state"] == "prior" and result["items"] == [{"issued": 2, "kind": "metadata_path"}]
        result["items"].clear()


def test_reject_a_replaced_prefix_even_if_original_had_no_notice():
    h = _episode()
    for end in (3, 4, 7):
        reader = notice.Cursor()
        reader.review(h[:end], compacted=False)
        copy = deepcopy(h)
        copy[1]["content"] = "unrelated"
        assert reader.review(copy, compacted=False) == {"state": "unverified"}
        assert reader.review(h, compacted=False) == notice.review(h, compacted=False)


def test_cache_can_be_added_but_not_replaced_removed_or_retyped():
    h = _episode()
    del h[0]["token_count"]
    reader = notice.Cursor()
    assert reader.review(h[:3], compacted=False) == {"state": "quiet"}
    h[0]["token_count"] = 1
    assert reader.review(h[:4], compacted=False) == {"state": "quiet"}
    for v in (True, -1, 2, None):
        h[0]["token_count"] = v
        assert reader.review(h[:5], compacted=False) == {"state": "unverified"}
    del h[0]["token_count"]
    assert reader.review(h[:5], compacted=False) == {"state": "unverified"}
    h[0]["token_count"] = 1
    assert reader.review(h[:7], compacted=False)["state"] == "first"


def test_half_batch_or_compaction_cannot_spend_a_notice_or_bypass_the_seal():
    h = _episode()
    reader = notice.Cursor()
    assert reader.review(h[:5], compacted=False) == {"state": "quiet"}
    assert reader.review(h[:6], compacted=False) == {"state": "unverified"}
    assert reader.review(h[:7], compacted=True) == {"state": "unverified"}
    assert reader.review(h[:7], compacted=False)["state"] == "first"
    assert reader.review(h[:5], compacted=False) == {"state": "unverified"}
    altered = deepcopy(h)
    altered[-2]["tool_call_id"] = "other"
    assert reader.review(altered, compacted=False) == {"state": "unverified"}
    assert reader.review(h, compacted=False)["state"] == "prior"


def test_previous_reply_wins_when_host_skips_receipts():
    h = _episode()
    reader = notice.Cursor()
    assert reader.review(h[:5], compacted=False)["state"] == "quiet"
    combined = reader.review(h[:8], compacted=False)
    assert combined == {
        "state": "prior",
        "phase": "reply",
        "turn": 2,
        "items": [{"issued": 2, "kind": "jq_index"}],
    }


def test_measurement_separates_silent_runs_and_stops_at_first():
    histories = [_example()["messages"], _episode(), _raw([query(IP)], [query(IP)])["messages"]]
    baseline, before = cost._pass(histories, "stateless", timing=False)
    streamed, after = cost._pass(histories, "cursor", timing=False)
    assert baseline == streamed
    assert after["all"]["boundaries"] == before["all"]["boundaries"] == 15
    assert after["quiet_runs"]["boundaries"] == 5
    assert after["until_first"]["boundaries"] == 1 + 4 + 5
    for key in before:
        assert after[key]["pending"] < before[key]["pending"]
    assert after["all"]["pending"] == after["until_first"]["pending"] == 6
    timed, times = cost._pass(histories, "cursor", timing=True)
    assert timed == baseline
    assert all(row["total_ms"] >= row["p95_ms"] >= 0 for row in times.values())
