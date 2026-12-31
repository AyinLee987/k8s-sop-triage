import pytest

from scripts import veto_result as r


@pytest.mark.parametrize("hits", [None, 0, 1, 3])
def test_error_and_equality_conditions_are_separate(hits):
    assert not r.selected("equal", "a", "a", 0, hits)
    assert not r.selected("both", "a", "b", 1, hits)
    assert not r.selected("both", "a", "a", None, hits)
    assert r.selected("both", "a", "a", 1, hits) == bool(hits)
    assert r.selected("equal", "a", "a", 1, hits) == (hits == 1)
    assert r.selected("error", "a", "a", 1, hits)


def record(svc="a", truth="a", n=2):
    return {
        "truth": truth,
        "emitter": svc,
        "errors": n,
        "answers": {"A1": (svc, True), "B1": (svc, True), "B2": (svc, False)},
    }


def line(name, n, hits):
    return {"services": {name: [[10, 0], [n, hits]]}}


def test_counterfactuals_keep_all_drafts_for_a_ticket_together_and_exclude_self():
    pages = {"q001": record(), "q002": record("b", "a", 0), "q003": record("c", "b", 0)}
    logs = {"q001": line("a", 3, 2), "q002": line("a", 5, 2), "q003": line("a", 3, 1)}
    out = r.evaluate(pages, logs)
    assert out["observations"]["q001"]["random"]["equal"] == [1, 2]
    assert out["observations"]["q001"]["random"]["both"] == [2, 2]
    exact = out["rules"]["equal"]
    assert exact["blocked_keys"] == ["q001A1", "q001B1"]
    assert exact["blocked_cases"] == exact["oracle"] == ["q001"]
    assert exact["random"]["blocked"] == 1
    assert exact["random"]["blocked_cases"] == 0.5
    assert exact["skipped"] == out["missing_log"] == ["q002", "q003"]


def test_no_coverage_is_not_evidence_of_no_errors():
    rows = {"u001": record(), "u002": record("a", "b"), "u003": record("a", "b", None)}
    logs = {"u001": line("a", 0, 0), "u002": line("a", 6, 0), "u003": line("a", 8, 3)}
    report = r.evaluate(rows, logs)
    assert report["missing_log"] == ["u001"] and report["zero_log"] == ["u002"]
    assert report["missing_trace"] == ["u003"]
    assert report["rules"]["both"]["caught"] == 0
    assert report["rules"]["error"]["caught"] == 2
    assert report["rules"]["both"]["random"]["caught"] == 2
    assert report["observations"]["u002"]["donors"] == 1
    with pytest.raises(ValueError):
        r.evaluate(rows, {})


def test_caller_fault_exposure_on_registered_tickets():
    obj = r.verified()
    assert len(obj["re2"]["observations"]) == 90
    assert obj["re2"]["rules"]["error"]["oracle"] == ["q037"]
    assert obj["re2"]["rules"]["error"]["blocked"] == 4
    assert obj["re2"]["rules"]["error"]["caught"] == 0
    assert obj["re3"]["rules"]["equal"]["caught"] == 4
    assert obj["re3"]["rules"]["both"]["blocked"] == 0
