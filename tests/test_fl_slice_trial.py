import io

import pytest

from scripts import fl_slice_eval as ev
from scripts import fl_slice_trial as t


def test_public_inputs_only_and_repeats():
    packet = {
        "id": 1342,
        "query": {"jq_expr": "field"},
        "response": "result",
        "old_score": "SECRET",
    }
    s = t.prompt(packet, "plain")
    assert "1342" not in s and "SECRET" not in s and t.SPEC not in s
    assert t.SPEC in t.prompt(packet, "spec")
    schedule = t.order([packet])
    assert schedule == t.order([packet])
    for i, b in enumerate(schedule, 1):
        assert {(r[0], r[1], r[2]) for r in b} == {(0, "plain", i), (0, "spec", i)}


def test_separate_preconditions_and_actual_results():
    step = {
        "risks": ["address_index", "port_missing"],
        "ready_label": False,
        "address": "string_index",
    }
    got = t.existing(step, {"category": "jq_index"}, t.fb.ADDRESS + " " + t.fb.PORTS)
    assert got["combined"] == "AP" and got["observed"] == "address"
    assert got["errors"] == "A"
    assert t.existing(step, {"category": "empty"}, None)["observed"] == "empty"
    assert (
        t.existing(step, {"category": "jq_iterate"}, t.fb.PORTS)["same_page"] is False
    )
    assert t.existing(step, {"category": "nonempty"}, t.fb.VISIBLE)["same_page"] is True


def test_unknown_is_not_correct_or_false_alarm():
    r = ev.compare([None, None, False], ("R", "ready", True))
    assert r["exact"] is None and r["false_alarm"] is None
    assert r["reply_ok"] is False
    assert ev.compare(["", "other", False], (None, None, None))["exact"] is False
    assert (
        ev.compare(["AP", "address", False], ("AR", "address", False))["missed"] == "P"
    )
    assert (
        ev.compare(["AP", "address", False], ("AR", "address", False))["false_alarm"]
        == "R"
    )


def test_all_first_visible_calls_matter():
    rows = [
        {"run": "a", "issued": 7, "visible": 4, "target": "AR", "detected": "AR"},
        {"run": "a", "issued": 2, "visible": 4, "target": "P", "detected": "P"},
        {"run": "a", "issued": 1, "visible": 5, "target": "A", "detected": ""},
        {"run": "b", "issued": 1, "visible": 2, "target": None, "detected": "R"},
    ]
    assert ev.first(rows)["hits"] == 1 and ev.first(rows)["unknown"] == 1
    rows[1]["detected"] = ""
    assert ev.first(rows)["hits"] == 0


def test_no_unknown_label_accepted_as_negative():
    item = {
        "risks": "none",
        "observed": "other",
        "same_page": "no",
        "reason": "checked",
    }
    assert ev.unpack(item) == ("", "other", False)
    assert ev.unpack({**item, "reason": " "}) == (None, None, None)
    assert ev.unpack({**item, "risks": "unknown"}) == (None, "other", False)
    s = io.StringIO()
    ev.publish(
        [
            {
                "run": "a",
                "issued": 1,
                "arm": "plain",
                "rep": 0,
                "detected": "",
                "target": None,
                "exact": False,
            }
        ],
        s,
    )
    assert "plain,0,none,?,0" in s.getvalue()


def test_references_require_two_independent_keys(tmp_path):
    for k in ("key", "ref_a", "ref_b"):
        (tmp_path / (k + ".json")).write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        t.references(tmp_path)
