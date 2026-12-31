from copy import deepcopy

import pytest

from scripts import judge_overlap_result as study


@pytest.fixture(scope="module")
def result():
    return study.verified()


def test_scope_and_one_cross_round_repeat(result):
    assert result["all"]["unique"] == 145
    assert result["repeated"] == [
        {"keys": ["365-FV07/original/1", "367-FV07/original/1"], "all_equal": True}
    ]
    assert result["historical"]["reports"] == 129
    assert result["historical"]["split"] == {}
    assert result["main"]["selected"]["reports"] == 55
    assert result["main"]["selected"]["sites"] == 19
    assert result["live"]["selected"]["reports"] == 6
    assert result["mail"]["selected"]["reports"] == 11
    assert result["all"]["split"] == {
        "367-FV07/G/2": ["success", "strict", "position", "ungraded"]
    }


@pytest.mark.parametrize("metric", ["success", "strict"])
def test_no_reversal_on_the_nineteen_sites(result, metric):
    row = result["main"][metric]
    assert {k: v["stable"] for k, v in row["groups"].items()} == {
        "keep": [14, 14],
        "all": [17, 17],
        "T": [18, 18],
        "U": [18, 18],
        "C": [18, 18],
    }
    assert row["matched"]["stable"] == ["2/3", "2/3"]
    diff = row["comparisons"]["C_keep"]
    assert (
        diff["gain"]["certain"]
        == diff["gain"]["possible"]
        == ["287-FL03", "287-FL04", "313-FL10", "318-H03"]
    )
    assert not diff["loss"]["possible"]
    assert row["comparisons"]["T_all"]["gain"]["certain"] == ["313-FL08"]
    assert row["original"]["all"]["different"] == ["313-FL08"]
    assert row["original"]["all"]["undecided"] == []
    assert result["live"][metric]["comparisons"]["C_keep"]["stable"] == [1, 1]


def test_one_secondary_cause_lost_on_unconditional_adoption(result):
    losses = result["main"]["losses"]
    assert losses["all_keep"]["credit"] == [
        ["313-FL08", 1, 2, {"C/1": 1, "original/1": 1}]
    ]
    assert all(not any(losses[k].values()) for k in ("C_keep", "C_T", "T_keep", "U_T"))


def test_mail_judge_ambiguity_is_not_revision_disagreement(result):
    v4, strict = (result["mail"][m] for m in ("success", "strict"))
    assert v4["original"]["G"]["undecided"] == ["367-FV07"]
    assert not v4["original"]["G"]["different"]
    assert v4["original"]["T"]["different"] == ["367-FV07"]
    assert v4["comparisons"]["G_P"]["total"] == [-1, 0]
    assert strict["comparisons"]["G_P"]["total"] == [0, 1]
    assert strict["comparisons"]["G_T"]["stable"] == [0, 1]
    assert strict["original"]["P"]["by_copy"] == [0, 1]


def test_shared_input_not_counted_as_independent():
    key = "365-FV07/original/1"
    data = study.archive.verified()
    data["365-FV07/G/1"] = deepcopy(data[key])
    with pytest.raises(ValueError):
        study.prepare(data, {"365-FV07": {"both": ["original/1", "G/1"]}})


def test_synthetic_mechanism_difference_when_both_locate():
    a = {"success": True, "strict": True, "extra": 0, "causes": [["对", "对"]]}
    b = {"success": True, "strict": False, "extra": 0, "causes": [["对", "如实未定"]]}
    record = {"input": "digest", "votes": [a, b]}
    assert study.conflicts({"site/G/1": record})["split"]["site/G/1"] == [
        "strict",
        "mechanism",
    ]
