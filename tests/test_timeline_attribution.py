"""The first proven intervention and the fields it would actually change."""

from copy import deepcopy

import pytest
from test_timeline_intervention import _synthetic

from experiments.business import intervention, timeline
from triage import timeline_review as review


@pytest.mark.parametrize("case", timeline.CASES)
def test_valid_citations_are_unordered_even_when_the_order_reference_is_wrong(case):
    ticket, store, rows = _synthetic(case)

    def check():
        return intervention.replay(ticket, rows, lambda q: timeline.query(store, q), False)

    report = rows[-1]["request"]
    report["events"].reverse()
    baseline = deepcopy(rows)
    assert review.locate(ticket, rows)["issue"] == "check_submission"
    kept, state = check()
    assert kept == rows == baseline
    assert state["state"] == "keep" and state["issue"] is state["step"] is None
    report["paid"] = "0" * 24
    corrected, state = check()
    assert (state["state"], state["issue"], state["step"]) == ("resubmit", "wrong_paid_reference", 5)
    assert state["changed_fields"] == ["paid"]
    assert (
        corrected[:-1] == baseline[:-1]
        and corrected[-1]["request"]["paid"] == baseline[-1]["request"]["paid"]
    )
    report["events"].append(report["events"][0])
    assert check()[1]["changed_fields"] == ["events", "paid"]


@pytest.mark.parametrize("value", [None, {}, 1, "x" * 24, ["a"]])
def test_protocol_rejection_is_known_before_dispatch(value):
    ticket, _, rows = _synthetic(timeline.Case("B00"))
    req = rows[0]["request"]
    for bad in ({"op": req["op"], "value": value}, {**req, "private_extra": 0}, {"op": req["op"]}):
        assert timeline.query({}, bad) == {"error": "invalid_query"}
        assert review.locate(ticket, [{"request": bad}]) == {"step": 1, "issue": "invalid_query"}
    assert review.locate(ticket, [{"request": req, "reply": {"matches": []}}]) == {
        "step": 1,
        "issue": "unavailable_result",
    }


def test_unknown_key_name_is_not_serialized_and_absent_null_is_not_accepted():
    ticket, store, rows = _synthetic(timeline.Case("B00"))
    report = rows[-1]["request"]
    assert report.pop("object") is None
    report["do not display this field"] = 1
    _, result = intervention.replay(ticket, rows, lambda q: timeline.query(store, q))
    assert result["changed_fields"] == ["extra_fields", "object"]
    assert "do not display" not in str(result)


@pytest.mark.parametrize("case", timeline.CASES)
def test_changed_event_count_is_evidence_specific(case):
    ticket, store, rows = _synthetic(case)
    rows[-1]["request"]["events"].pop()
    _, state = intervention.replay(ticket, rows, lambda q: timeline.query(store, q))
    assert state["changed_fields"] == ["events"] and state["step"] == 5
