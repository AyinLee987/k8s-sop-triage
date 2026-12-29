import pytest

from scripts import history_first_score as score


def trial():
    return {
        k: {"issue": "", "usage": [2, 1, 0], "alerts": []} for k in score.task.design()
    }


def sample(rows, slot, arm="body", r=1):
    key = next(k for k, tup in score.task.design().items() if tup == (slot, arm, r))
    return rows[key]


def test_no_credit_for_a_later_synonym_or_for_the_list_if_prose_came_first():
    rows = trial()
    sample(rows, "12")["alerts"] = [["body", 0, [6850, 6870], "ad_slow"]]
    sample(rows, "12", "list")["alerts"] = [["list", 2, [1, 2, 20], "ad_slow"]]
    sample(rows, "12", "both")["alerts"] = [["body", 0, [6414, 6435], "ad_slow"]]
    result = score.summarize(rows)
    assert result["split"][0]["first"] == []
    assert result["split"][0]["late_only"] == ["12"]
    assert result["split"][0]["row"] == ["12"]
    assert result["both"][0]["first"] == ["12"]
    assert result["both"][0]["top"] == ["12"]
    assert result["cost"]["both"] == [144, 72, 0]


def test_early_warning_never_saved_by_correct_lower_row():
    rows = trial()
    sample(rows, "02")["alerts"] = [["body", 0, [20, 30], "cart_error"]]
    sample(rows, "02", "list")["alerts"] = [["list", 3, [1, 0, 8], "cart_error"]]
    sample(rows, "22")["alerts"] = [["body", 0, [20, 30], "cpu"]]
    sample(rows, "04")["alerts"] = [["body", 0, [20, 30], "payment"]]
    sample(rows, "17", "list")["alerts"] = [["list", 2, [0, 0, 8], "wait"]]
    sample(rows, "07")["alerts"] = [["body", 0, [20, 30], "ad_error"]]
    result = score.summarize(rows)
    first = result["split"][0]
    assert first["row_first"] == first["first"] == ["02"]
    assert first["top"] == []
    assert first["counts"] == {
        "early": 1,
        "row": 1,
        "cpu": 1,
        "control": 1,
        "old": 1,
        "unresolved": 1,
        "alerts": 6,
    }
    assert first["non_target"] == ["04", "07"]
    assert result["list"][0]["top"] == ["02"]


def test_repeated_reports_from_one_scene_do_not_make_independent_cases():
    rows = trial()
    sample(rows, "12")["alerts"] = [["body", 0, [6412, 6435], "ad_slow"]]
    sample(rows, "34")["alerts"] = [["body", 0, [3632, 3640], "ad_slow"]]
    result = score.summarize(rows)["body"][0]
    assert result["top"] == ["12", "34"]
    assert result["scenes"] == ["FV08"]


def test_missing_prefix_cannot_be_called_a_clean_first_alert():
    rows = trial()
    sample(rows, "02").update(issue="exit", usage=None)
    sample(rows, "02", "list")["alerts"] = [["list", 3, [1, 0, 8], "cart_error"]]
    sample(rows, "34")["alerts"] = [["body", 0, None, "ad_slow"]]
    result = score.summarize(rows)["split"][0]
    assert result["row"] == result["missing"] == ["02"]
    assert result["top"] == result["first"] == []
    assert result["counts"]["invalid"] == 1


@pytest.mark.parametrize(
    "change",
    [
        {"alerts": [["list", 3, [1, 0, 8], "cart_error"]]},
        {"alerts": [["body", 0, [0, 7], "cart_error"]]},
        {"alerts": [["body", 0, [1, 10], "cpu"]]},
        {"alerts": [["body", 0, [1, 10], "unsupported"]]},
        {"alerts": [["body", 0, [1, 10], "cart_error"]], "issue": "exit"},
        {"usage": [9, 1, 10]},
        {"usage": None},
        {"usage": [True, 1, 1]},
    ],
)
def test_reject_invalid_ledgers(change):
    rows = trial()
    sample(rows, "02").update(change)
    with pytest.raises(ValueError):
        score.summarize(rows)
