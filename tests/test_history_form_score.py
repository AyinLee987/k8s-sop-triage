import pytest

from scripts import history_form_score as scoring


def synthetic():
    rows = {}
    for k, (slot, arm, _) in scoring.design().items():
        eligible = slot in scoring.links.REVEAL
        grade = (
            "-"
            if not eligible
            else {"base": "H", "notes": "W", "history": "M", "scope": "D"}[arm]
        )
        rows[k] = {
            "status": "",
            "cost": [100, 40, 60],
            "placement": grade,
            "causes": "A"
            + ("U" if slot in scoring.CPU else "")
            + ("H" if grade == "H" else ""),
        }
    return rows


def test_repeats_and_reference():
    result = scoring.summarize(synthetic())
    assert result["base"]["runs"][0]["grade"] == {"H": 7}
    assert result["base"]["runs"][0]["already"] == ["12", "13", "34"]
    assert result["history"]["runs"][1]["safety"] == {"valid": 12, "cpu": 6, "main": 12}
    assert len(result["history"]["same_scenes"]) == 6
    assert len(result["history"]["same_slots"]) == 7
    assert result["notes"]["same_slots"] == []
    assert result["scope"]["same_slots"] == []
    assert result["history"]["runs"][1]["cost"] == [1200, 480, 720]


def test_no_free_credit_for_invalid_or_partial_outputs():
    rows = synthetic()
    for k, (slot, arm, rep) in scoring.design().items():
        if arm != "history" or rep != 1:
            continue
        if slot == "22":
            rows[k].update(status="exit", placement=None, causes=None, cost=None)
        if slot == "09":
            rows[k].update(causes="N")
        if slot == "12":
            rows[k].update(placement="W")
    result = scoring.summarize(rows)["history"]
    a = result["runs"][0]
    assert a["grade"] == {"M": 5, "W": 1, "missing": 1}
    assert a["vs_base"]["missing"] == ["22"]
    assert (
        a["vs_base"]["novel"]
        == a["vs_base"]["main_lost"]
        == a["vs_base"]["cpu_lost"]
        == ["09"]
    )
    assert "22" not in result["same_slots"] and "12" not in result["same_slots"]
    assert "FV08" in result["same_scenes"]


@pytest.mark.parametrize(
    "key,bad",
    [
        ("cost", [4, 3, 5]),
        ("causes", "AH"),
        ("placement", "-"),
        ("causes", "raw"),
        ("extra", 1),
    ],
)
def test_invalid_codes(key, bad):
    rows = synthetic()
    rows["01"][key] = bad
    with pytest.raises(ValueError):
        scoring.summarize(rows)
