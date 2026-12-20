import json

import pytest
from test_cart_repair_desk import _job

from scripts import cart_repair_choices as trial


def test_data_independent_prompt_and_no_plans_in_extra_counts():
    jobs = [_job(i) for i in range(6)]
    assert len({trial.start(j) for j in jobs[:3]}) == 1
    assert len({trial.review(i, "total") for i in range(6)}) == 1
    assert len({trial.review(i, "stages") for i in range(3)}) == 3
    for i in range(6):
        assert not any(k in trial._counts(i) for k in ("302", "500 的行数", "方案", "plan", "FX", "建议"))
    assert "120 行命中" in trial._counts(1)
    assert "未补查" in trial.report(jobs[0], "-")


def test_only_supported_counts_score_even_for_a_lucky_guess():
    j = _job(0)
    assert trial.score(j, "FXWL", "FXL", 2, 0)["fixed"]
    assert trial.score(j, "FXL", "FXWL", 2, 0)["worse"]
    wrong = trial.score(j, "FXWL", "FXWL", 2, 0)
    assert not wrong["exact"] and wrong["unsupported"]
    assert trial.score(j, "FXWL", "FXWL", None, None)["abstained"]
    assert trial.score(_job(5), "WL", "FW", 1, 1)["union"]
    assert trial.score(_job(3), "-", "-", None, None)["unused"]
    assert trial.score(_job(3), "-", "-", 0, 0)["exact"]
    for value in (False, -1, 0.0, "0"):
        with pytest.raises(ValueError):
            trial.score(j, "FXL", "FXL", value, 0)


@pytest.mark.parametrize("plan", [None, False, {}, "", " F", "XWLF", "FLF", "--", "Q"])
def test_invalid_selection(plan):
    with pytest.raises(ValueError):
        trial.mask(plan)


def substitute_pages(jobs):
    # Replace only the fixture digests with those of the small test double.
    data = json.loads(trial.SAMPLE.read_bytes())
    deck = trial.assignment()
    for row in data["runs"]:
        i, arm = deck[row["id"]]
        row["digest"] = trial.stamp(jobs[i], i, arm, row["second"])
    return data


def test_record_scores_and_mutations():
    jobs = [_job(i) for i in range(6)]
    record = substitute_pages(jobs)
    totals = trial.summarize(jobs, record)
    for arm, hits, reads, rows in (("total", 1, 5, 362), ("stages", 3, 4, 7)):
        key = totals[arm]["disjoint"]
        all_cases = totals[arm]["all"]
        assert key["initial"] == 1 and key["exact"] == key["revised"] == hits
        assert (all_cases["reads"], all_cases["rows"]) == (reads, rows)
        assert all_cases["unused"] == all_cases["union"] == 1
        assert all_cases["exact"] == hits + 2
        assert all_cases["worse"] == all_cases["unsupported"] == 0
    for name, value in (
        ("model", "other"),
        ("effort", "high"),
        ("runs", record["runs"][:-1]),
        ("runs", [record["runs"][0]] * 12),
    ):
        with pytest.raises(ValueError):
            trial.summarize(jobs, {**record, name: value})
    record["runs"][0]["digest"] = "changed"
    with pytest.raises(ValueError):
        trial.summarize(jobs, record)
