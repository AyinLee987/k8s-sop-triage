"""Synthetic evaluator bookkeeping, including multiple investigations of the same question."""

import copy

import pytest

from scripts import review_audit as audit


def sample():
    names = ["FL02-r1.json", "FL02-r2.json"]
    key, grades = {}, []
    for rep, name in enumerate(names, 1):
        run = "FL02-" + ("B" if rep == 1 else "A")
        key[run] = {
            "tag": "v4-learn-S0",
            "repeat": rep,
            "answer_file": f"results/holmes_batch/v4-learn-S0/{name}",
        }
        grades.append(
            {
                "run": run,
                "id": f"v4-learn-S0 FL02 r{rep}",
                "pass": rep == 1,
                "json_ok": True,
                "extra": [{"basis": "sensitive text"}] if rep == 2 else [],
                "extra_count": rep - 1,
                "causes": [{"cause": "FL02#1", "fate": "找到"}],
            }
        )
    return grades[::-1], key, names


def test_grade_join_is_by_identity_not_zip_and_counts_unique_questions():
    grades, key, names = sample()
    result = audit.match(grades, key, names)
    assert result[names[0]]["passed"] and not result[names[1]]["passed"]
    output = audit.report(
        [
            {
                "name": name[:-5],
                "checks": {"log_parameter_retry"},
                "state": "review",
                "editable": False,
                **result[name],
            }
            for name in names
        ]
    )
    assert "1 题共 2 次调查" in output and "1/2" in output
    assert "有核查点 | 1 | 1 | 1" in output
    assert "sensitive text" not in output and "FL02-A" not in output


@pytest.mark.parametrize(
    "change", ["duplicate", "missing", "wrong_id", "wrong_tag", "wrong_file", "status", "count", "unknown_fate"]
)
def test_bad_mapping_or_unknown_annotation_stops_the_audit(change):
    grades, key, names = sample()
    if change == "duplicate":
        grades[1] = copy.deepcopy(grades[0])
    elif change == "missing":
        grades.pop()
    elif change == "wrong_id":
        grades[0]["id"] = grades[1]["id"]
    elif change == "wrong_tag":
        key["FL02-A"]["tag"] = "other"
    elif change == "wrong_file":
        key["FL02-A"]["answer_file"] = key["FL02-B"]["answer_file"]
    elif change == "status":
        grades[0]["pass"] = "false"
    elif change == "count":
        grades[0]["extra_count"] = True
    else:
        grades[0]["causes"][0]["fate"] = "unseen"
    with pytest.raises(ValueError):
        audit.match(grades, key, names)


@pytest.mark.parametrize("ids", [["FL03#1"], ["FL02#1", "FL02#1"], ["FL02#2"], ["FL02#1", "FL02#2"], []])
def test_mismatched_cause_coverage_does_not_reach_fate_counts(ids):
    grades, key, names = sample()
    grades[0]["causes"] = [{"cause": cid, "fate": "找到"} for cid in ids]
    with pytest.raises(ValueError):
        audit.match(grades, key, names)


def test_manifest_detects_a_missing_cause_across_every_repeat_and_order_is_by_id():
    grades, key, names = sample()
    for link in key.values():
        link["cause_ids"] = ["FL02#1", "FL02#2"]
    with pytest.raises(ValueError):
        audit.match(grades, key, names)
    for row in grades:
        row["causes"].insert(0, {"cause": "FL02#2", "fate": "漏掉"})
        row["pass"] = False
    result = audit.match(grades, key, names)
    assert [result[name]["fates"] for name in names] == [["找到", "漏掉"]] * 2
    assert grades[0]["causes"][0]["cause"] == "FL02#2"
