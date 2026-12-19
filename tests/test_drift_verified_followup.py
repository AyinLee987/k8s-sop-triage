"""Keep issue time, qualified evidence and later nonempty pages separate."""

import json
from copy import deepcopy

import pytest
from test_decision_ports import GUARDED, PARTIAL, _failure
from test_drift_endpoint_changes import _NUMBER, _VALUES, CORRECT, _bad
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from scripts import drift_followup as review


def _inspect(raw):
    h = raw["messages"]
    before = deepcopy(h)
    result = review.inspect(h, verified=True)
    assert before == h
    summary = review._evidence_counts(result["rows"])
    text = review.render({"counts": review.count(result), "evidence": summary, "records": {"demo": result}})
    for token in (
        "synthetic-test-value",
        ".items[]",
        "tool_call_id",
        "metadata.",
        "boutique",
        "Cannot index",
    ):
        assert token not in json.dumps(result) + text
    return result["rows"], summary, text


def test_only_observed_partial_fields_after_change():
    raw = _raw([_bad(_NUMBER)], [query(CORRECT, _VALUES)])
    [row], counts, text = _inspect(raw)
    assert row["verified_by"] == "reply" and row["verified_from"] == 2
    assert row["first_rows"] == row["immediate"] == [2]
    assert row["single_page"]["fields"] == ["addresses"]
    assert row["single_page"]["missing"] == ["port_number"] and counts["partial"] == 1
    assert "#1（1） | 是 | 回包 | #2 | #2（3）" in text
    assert "已见地址" in text and "未核实端口号" in text
    assert not review.inspect(raw["messages"])["rows"]


def test_overlapping_origins_share_one_later_receipt_without_double_counting_it():
    bad, good = query(IP, err=BAD_IP), query(ADDRESS, OK)
    raw = _raw([bad], [bad], [good])
    rows, counts, text = _inspect(raw)
    assert [(r["issued"], r["verified_by"], r["first_batch"]) for r in rows] == [
        (1, "reply", True),
        (2, "draft", False),
    ]
    assert rows[0]["immediate"] == [2] and rows[0]["first_rows"] == [3]
    assert rows[0]["single_page"] == rows[1]["single_page"]
    assert counts["page_links"] == 2 and counts["distinct_pages"] == 1
    assert counts["first_with_rows"] == counts["first_immediate"] == counts["first_full"] == 1
    assert counts["full"] == 2
    assert "ready 别名不能证明" in text


def test_one_batch_multiple_issues_and_unrelated_nonempty_page():
    raw = _raw(
        [query(IP, err=BAD_IP), _failure(GUARDED)],
        [query(ADDRESS, OK, kind="services")],
        [query(ADDRESS, OK)],
    )
    rows, counts, _ = _inspect(raw)
    assert counts["first_actions"] == 2 and counts["batches"] == 1 and counts["reply"] == 2
    assert rows[1]["kind"] == "nested_port_iteration"
    for row in rows:
        assert row["first_query"] == [4] and not row["immediate"]
    assert "single_page" not in rows[1] or rows[1]["single_page"]["state"] == "partial"
    assert not _inspect(_raw([_failure(PARTIAL)]))[0]


def test_reversed_replies_and_same_turn_do_not_become_later_evidence():
    raw = _raw([query(IP, err=BAD_IP), query(ADDRESS, OK)])
    h = raw["messages"]
    first = _inspect(raw)
    h[-3:-1] = reversed(h[-3:-1])
    assert _inspect(raw) == first
    [row], counts, text = first
    assert not row["opportunity"] and not row["immediate"] and not row["first_rows"]
    assert "single_page" not in row and counts["unconfirmed"] == 1
    assert "直接交卷" in text


def test_later_archive_consistency_is_required_even_when_output_was_successful():
    raw = example({"limit": 60}, {})
    h, archive = raw["messages"], raw["tool_calls"]
    before = deepcopy((h, archive))
    record = review.audit(h, archive, verified=True)
    assert (h, archive) == before
    [row] = record["rows"]
    assert row["immediate"] == row["first_rows"] == [2] and row["single_page"]["issued"] == [3]
    assert row["single_page"]["pages"][0]["shown"] == 1
    archive[2]["result"]["data"] += "private"
    with pytest.raises(ValueError):
        review.audit(h, archive, verified=True)


def test_drift_followup_verified_does_not_change_original_series(monkeypatch):
    raw = example()
    monkeypatch.setattr(review.redecision, "histories", lambda: [("one", raw["messages"], raw["tool_calls"])])
    old = review.collect()
    new = review.collect(verified=True)
    assert old == review.collect() and "evidence" not in old
    assert old["counts"] == new["counts"]
    assert new["evidence"]["runs_with_issues"] == new["evidence"]["first_actions"] == 1
    assert new["evidence"]["full"] == 1
    assert "显示 1/1 行" in review.render(new)
