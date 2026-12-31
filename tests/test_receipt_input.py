from copy import deepcopy

import pytest

from scripts import receipt_input as model


def row(status="confirmed", name="checkoutservice", kind="network"):
    c = status == "confirmed"
    return {
        "roots": [[[name], "primary", kind]],
        "queries": {"calls": 17, "failed": 1},
        "elapsed": 433,
        "submitted": True,
        "report": "1" * 64,
        "checkpoint": {
            "trigger": 16,
            "page_bytes": 1024,
            "remaining": 16,
            "page_digest": "2" * 64,
            "after_ok": 1,
            "after": 1,
            "registered": True,
            "to_receipt_s": 9,
            "to_next_s": 10,
            "first": "emailservice",
            "statement": {
                "service": name if c else "unknown",
                "mechanism": kind if c else "unknown",
                "status": status,
                "next": "emailservice",
                "next_matches": True,
                "pages": [1, 15],
                "length": 14,
                "quote": "3" * 64,
            },
        },
    }


def test_confirmed_not_equivalent_to_a_correct_final_report():
    record = row()
    model.check_arm("C", record)
    early = model.claims("FV03", record)
    assert early["key"] == "same" and early["checklist_retained"]
    assert model.claims("FV07", record)["key"] == "different_target"
    other = row(kind="app")
    other["roots"] = None
    assert model.claims("FV03", other)["key"] == "different_mechanism"
    assert model.claims("FV03", other)["checklist_retained"] is None


@pytest.mark.parametrize("state", ["interval", "open"])
def test_declining_to_commit_is_not_a_mistake(state):
    record = row(status=state)
    model.check_arm("C", record)
    assert model.claims("FV03", record) is None


def test_bad_reference_or_time_and_wrong_arm_detected():
    original = row()
    for field, value in [
        ("pages", [17]),
        ("next_matches", False),
        ("service", "unknown"),
    ]:
        copy = deepcopy(original)
        copy["checkpoint"]["statement"][field] = value
        with pytest.raises(ValueError):
            model.check_arm("C", copy)
    for name in ("A", "B"):
        with pytest.raises(ValueError):
            model.check_arm(name, original)
    original["checkpoint"]["to_next_s"] = 8
    with pytest.raises(ValueError):
        model.check_arm("C", original)


def test_timeline_checks_timing_success_and_cited_return():
    data = row()
    data["steps"] = [[i, i + 0.001, "pods", "resource", "ok"] for i in range(1, 16)]
    data["steps"][3][-1] = "error"
    data["steps"] += [
        [16, 16.25, "logs", "frontend", "ok"],
        [26.25, 26.33, "logs", "emailservice", "ok"],
    ]
    data["checkpoint"].update(at_s=16.25, first_ok=True)
    model.check_steps(data)
    for field, value in [("first", "adservice"), ("after_ok", 0), ("to_next_s", 9.1)]:
        bad = deepcopy(data)
        bad["checkpoint"][field] = value
        with pytest.raises(ValueError):
            model.check_steps(bad)
    data["checkpoint"]["statement"]["pages"] = [4]
    with pytest.raises(ValueError):
        model.check_steps(data)
