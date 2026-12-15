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
                "causes": [{"fate": "找到"}],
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
