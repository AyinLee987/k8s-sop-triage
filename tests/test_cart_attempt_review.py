"""A single logical call does not imply a single native gRPC attempt."""

import json
from copy import deepcopy

import pytest
from test_cart_attempt import panel

from experiments.business import cart_attempt_review as audit
from triage import quote_attempts as qa


def packet(scope="attempt", complete=True, spans=("Unavailable", "OK")):
    return {"scope": scope, "complete": complete, "spans": list(spans)}


def test_one_successful_span_does_not_exclude_prior_failure():
    for scope in ("logical", "either", "unknown"):
        note = qa.review(packet(scope, spans=["OK"]))
        assert note["attempts"] is note["failed_attempts"] is note["recovered"] is None
        assert note["final"] == (None if scope == "unknown" else "OK")
        assert "尚不能确定尝试次数" in qa.describe(note)
    exact = qa.review(packet(spans=["OK"]))
    assert exact["attempts"] == 1 and exact["recovered"] is False


def test_exact_counts_use_all_ended_client_attempts_only():
    for scope in ("attempt", "either"):
        note = qa.review(packet(scope, spans=["Unavailable", "Unavailable", "OK"]))
        assert note == {
            "observed_spans": 3,
            "attempts": 3,
            "failed_attempts": 2,
            "final": "OK",
            "recovered": True,
            "next_check": "arrival",
        }
        assert "前面发生过失败" in qa.describe(note)
        assert "无法证明服务端执行次数" in qa.describe(note)
        errors = qa.review(packet(scope, spans=["Unimplemented"] * 3))
        assert errors["failed_attempts"] == 3 and errors["recovered"] is False
    assert qa.review(packet("unknown"))["attempts"] is None


@pytest.mark.parametrize(
    "view",
    [
        None,
        [],
        {},
        packet("arbitrary"),
        packet(1),
        packet(complete=1),
        packet(spans=[]),
        packet(spans=["OK", "Unavailable"]),
        packet(spans=["OK", "OK"]),
        packet(spans=["OK "]),
        packet(spans=[{}]),
        packet(spans=["Unavailable"] * 129),
        packet("logical"),
        {**packet(), "spans": "OK"},
        {**packet(), "spans": ("OK",)},
        *[
            {**packet(), field: 1}
            for field in ("Attempts", "Mode", "Case", "Registry", "Entered", "HTTP", "traceparent")
        ],
    ],
)
def test_refuse_invalid_or_label_enriched_views(view):
    assert qa.review(view) is None
    assert qa.describe(None) == ""


def test_unverified_coverage_cannot_establish_final_or_count():
    for spans in ([], ["OK"], ["Unavailable"], ["Unavailable", "OK"]):
        note = qa.review(packet(complete=False, spans=spans))
        assert note["attempts"] is note["final"] is note["failed_attempts"] is note["recovered"] is None
        assert note["next_check"] == "coverage"


def test_only_status_projections_reach_review_and_order_is_irrelevant(monkeypatch):
    rows = panel()
    before = deepcopy(rows)
    check = qa.review
    calls = []

    def inspect(view):
        calls.append(view)
        assert set(view) == {"scope", "complete", "spans"}
        assert all(s in {"Unavailable", "OK", "Unimplemented"} for s in view["spans"])
        return check(view)

    monkeypatch.setattr(qa, "review", inspect)
    report = audit.measure(rows)
    assert rows == before and calls
    assert report["incomplete"] == {"deletion_patterns": 28, "abstained": 28}
    assert audit._score(rows, "either") == audit._score(list(reversed(rows)), "either")
    summary = report["summary"]
    assert [r["count_spans_wrong"] for r in summary.values()] == [4, 0, 4, 4]
    assert [r["identifiable_in_panel"] for r in summary.values()] == [0, 8, 4, 4]
    assert [r["exact"] for r in summary.values()] == [0, 8, 4, 0]
    assert [r["abstained"] for r in summary.values()] == [8, 0, 12, 16]
    assert all(r["incorrect"] == 0 for r in summary.values())
    assert report["collisions"]["unary"] == [
        {"spans": ["OK"], "possible_attempts": [1, 2, 3]},
        {"spans": ["Unavailable"], "possible_attempts": [1, 3]},
        {"spans": ["Unimplemented"], "possible_attempts": [1, 3]},
    ]


def test_report_contains_no_injected_case_label(monkeypatch, tmp_path):
    monkeypatch.setattr(audit.cart_attempt, "capture", lambda _: panel())
    out = tmp_path / "retry.json"
    argv = ["--source", str(tmp_path), "--out", str(out), "--repeats", "2"]
    audit.main(argv)
    raw = out.read_bytes()
    assert json.loads(raw)["summary"]["stats"]["recovered_identified"] == 2
    assert b"recover_two" not in raw and b"paymentservice" not in raw
    with pytest.raises(SystemExit):
        audit.main(argv)
