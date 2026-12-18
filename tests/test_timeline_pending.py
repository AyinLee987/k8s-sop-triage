"""Stop each investigation just before the next receipt, including alternate paths."""

from copy import deepcopy

import pytest
from test_timeline_intervention import _synthetic

from experiments.business import timeline
from triage import timeline_review as review

CLEAR = {"state": "clear", "issue": None, "step": None}


@pytest.mark.parametrize("case", timeline.CASES)
def test_all_valid_orders_and_alternative_queries(case):
    ticket, _, rows = _synthetic(case)
    original = deepcopy(rows)
    ledger, trace, activity, control = rows[:-1]
    assert [r["request"]["op"] for r in (ledger, trace, activity)] == ["ledger", "trace", "activity"]
    # List all topological sorts: ledger before trace before the corroborating
    # source. Activity is independent. Do not require the reference order.
    for i in range(4):
        path = [ledger, trace, control]
        path.insert(i, activity)
        path.append(rows[-1])
        for j, row in enumerate(path):
            assert review.pending(ticket, path[:j], row["request"]) == CLEAR
    for j in (1, 2, 3):
        assert review.pending(ticket, rows[:j], ledger["request"]) == {
            "state": "flag",
            "step": j + 1,
            "issue": "duplicate_query",
        }
    assert review.pending(ticket, [ledger], {"op": "trace", "value": "0" * 24}) == {
        "state": "flag",
        "step": 2,
        "issue": "wrong_order",
    }
    for op in {"capture", "key", "retries"} - {control["request"]["op"]}:
        request = {**control["request"], "op": op}
        before = review.pending(ticket, [ledger, trace], request)
        assert before == {"state": "flag", "step": 3, "issue": "wrong_evidence_channel"}
        for reply in ({"matches": []}, {"matches": [{"id": "private"}]}):
            prefix = [ledger, trace, {"request": request, "reply": reply}]
            assert review.pending(ticket, prefix, activity["request"]) == before
    assert rows == original


@pytest.mark.parametrize("case", timeline.CASES)
def test_only_the_current_decision_can_introduce_a_bad_field(case):
    ticket, _, rows = _synthetic(case)
    answer = deepcopy(rows[-1]["request"])
    answer["events"].reverse()
    assert review.pending(ticket, rows[:-1], answer) == CLEAR
    for field, value in (
        ("paid", "a" * 24),
        ("latest", "a" * 24),
        ("events", []),
        ("object", "other"),
        ("mechanism", "other"),
    ):
        finding = review.pending(ticket, rows[:-1], {**answer, field: value})
        assert finding["step"] == 5 and finding["fields"] == [field] and finding["state"] == "flag"
        assert str(value) not in str(finding)
    for k in range(4):
        assert review.pending(ticket, rows[:k], answer) == {
            "state": "flag",
            "issue": "premature_submit",
            "step": k + 1,
        }


def test_unknown_prerequisites_are_not_retroactive_and_broken_observations_are_not_proof():
    task, _, rows = _synthetic(timeline.Case("B00"))
    wrong_order = review.pending(task, [], rows[1]["request"])
    assert wrong_order == {"state": "abstain", "step": None, "issue": "unresolved_prerequisite"}
    assert review.pending(task, [rows[1], rows[0]], rows[2]["request"]) == wrong_order
    assert review.pending(task, [rows[0]], rows[0]["request"])["step"] == 2
    assert review.pending(task, rows, rows[-1]["request"])["state"] == "abstain"
    for edit in ({"query_limit": 5}, {"version": "old"}, {"prompt_revision": 2}):
        assert review.pending({**task, **edit}, [], rows[0]["request"])["state"] == "abstain"
    for bad in (None, {}, {"matches": []}, {"matches": [{}]}):
        prefix = [{**rows[0], "reply": bad}]
        result = review.pending(task, prefix, rows[1]["request"])
        assert result["state"] == "abstain" and result["step"] is None
