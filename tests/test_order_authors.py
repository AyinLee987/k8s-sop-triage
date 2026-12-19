"""Controls for a staged selection and reporting task, independent of author responses."""

import hashlib
import json
from copy import deepcopy

import order_authors as study
import pytest

_DIGESTS = {
    "A": "a72cca2703a44e14ffe372beacb235eb7c4baa3d993e59d8048a2ca3c857d750",
    "B": "cf80d27d67ea6eafc105b8c9f5cf242cfb0f081ceaca97a9ea5fcd3724105a10",
    "C": "aaa7988614eadc02f449fb5bf989f06929f659aaf53becbf240baad2d52fa942",
}


def _control():
    packs = {}
    for pack in study.CASES:
        turns = packs[pack] = {phase: {"calculation": False, "tickets": {}} for phase in study.PROMPTS}
        for code, rows in study.packet(pack)["tickets"].items():
            unique = {v["order"]: v for v in rows}
            turns["select"]["tickets"][code] = [v["ref"] for v in reversed(list(unique.values()))]
            turns["median"]["tickets"][code] = sorted(v["gap_ms"] for v in unique.values())[11]
            turns["review"]["tickets"][code] = None
    return packs


def test_balance_and_locked_order_evidence():
    for pack, expected in _DIGESTS.items():
        data = study.packet(pack)
        assert hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest() == expected
        assert sorted(len(page) for page in data["tickets"].values()) == [23, 27]
        for page in data["tickets"].values():
            assert len({v["ref"] for v in page}) == len(page)
            assert len({v["order"] for v in page}) == 23
            assert len({(v["order"], v["gap_ms"], v["checkout_ms"]) for v in page}) == 23
            assert all(100 <= v["gap_ms"] < v["checkout_ms"] < 1000 for v in page)
            assert len({v["gap_ms"] for v in page}) == 22


def test_correct_control_and_other_references():
    packs = _control()
    for p, turns in packs.items():
        for k, rows in study.packet(p)["tickets"].items():
            turns["select"]["tickets"][k] = [
                v["ref"] for v in rows if v["ref"] not in {"B01", "B02", "B03", "B04"}
            ]
    before = deepcopy(packs)
    result = study.score(packs)
    assert before == packs
    assert +result["summary"] == {"draft_ok": 6, "reviewed_ok": 6, "right_given_selection": 6}
    assert not result["consider_assistance"] and not result["authors_with_errors"]


@pytest.mark.parametrize("refs", [[], False, None, ["A00"], [["A01"]], ["B01"], [True]])
def test_ineligible_or_unknown_reference_is_not_a_correct_sample(refs):
    page = study.packet("A")["tickets"]["C6"]
    row = study._state(page, refs, 241)
    assert row["unreadable"] and row["first"] == "select" and not row["ok"]


@pytest.mark.parametrize("value", [True, False, "241", None, 0, float("nan")])
def test_invalid_value_is_never_selected_as_a_correct_number(value):
    packs = _control()
    packs["A"]["median"]["tickets"]["C6"] = value
    summary = study.score(packs)["summary"]
    assert summary["unreported"] == summary["wrong_median_only"] == 1
    assert summary["draft_ok"] == 5


def test_counting_duplicates_can_leave_the_number_unchanged():
    page = study.packet("B")["tickets"]["P5"]
    result = study._ticket(page, [v["ref"] for v in page], 250, None)
    assert result["before"]["value_ok"] and result["before"]["calculation_ok"]
    assert result["before"]["first"] == "select" and result["counts"]["coincident"]
    assert not result["before"]["ok"]
    refs = [v["ref"] for v in page if int(v["ref"][1:]) > 4 or v["ref"][0] == "A"]
    refs[1] = refs[0]
    assert not study._state(page, refs, 250)["sample_ok"]


def test_correction_wrong_attribution_and_damage_are_separate():
    packs = _control()
    a = packs["A"]
    b = packs["B"]
    for doc, k, first in ((a, "C6", "median"), (a, "K2", "select"), (b, "R9", "median")):
        doc["review"]["tickets"][k] = {
            "first": first,
            "rows": doc["select"]["tickets"][k],
            "ms": doc["median"]["tickets"][k],
        }
        doc["median"]["tickets"][k] += 1
    assert not study.score(packs)["consider_assistance"]
    b["review"]["tickets"]["R9"]["ms"] += 2
    a["review"]["calculation"] = True
    b["review"]["tickets"]["P5"] = {"first": "select", "rows": ["B01"], "ms": 250}
    result = study.score(packs)
    assert result["consider_assistance"] and result["net"] == 1
    counts = result["summary"]
    assert counts["repaired"] == 2 and counts["regressed"] == 1
    assert counts["located_unresolved"] == counts["wrong_again"] == 1
    assert counts["wrong_location_repaired"] == counts["located_and_repaired"] == 1
    assert result["used_computation"]["review"] == 1
    b["review"]["tickets"]["P5"] = {}
    assert study.score(packs)["summary"]["invalid_revision"] == 1
    del b["review"]["tickets"]["P5"]
    with pytest.raises(ValueError):
        study.score(packs)


def test_first_submissions_have_no_natural_opportunity_to_repair():
    path = study.Path(__file__).with_name("fixtures") / "order_author_responses.json"
    result = study.score(json.loads(path.read_text(encoding="utf8")))
    assert +result["summary"] == {"draft_ok": 6, "reviewed_ok": 6, "right_given_selection": 6}
    assert result["used_computation"] == {"select": 0, "median": 3, "review": 2}
    assert result["authors_with_errors"] == result["net"] == 0
    assert result["consider_assistance"] is False
