import json

import pytest

from scripts import skip_live_score as s


@pytest.fixture(autouse=True)
def synthetic_rubric(monkeypatch):
    def truth(k):
        return [{"decidable": True}] + ([{"decidable": False}] if k == "FV07" else [])

    monkeypatch.setattr(s.paired.trial.judge, "_truth", truth)


def grade(k, *, mail="对", extra=0, cpu=True):
    causes = [["对", "对"]]
    if k == "FV07":
        if not cpu:
            causes[0] = ["错", "-"]
        causes.append(["对", mail] if mail != "-" else ["没定", "-"])
    return {
        "causes": causes,
        "extra": extra,
        "success": not extra and cpu and mail in ("对", "如实未定"),
        "strict": not extra and cpu and mail == "对",
    }


def entry(marks):
    return {
        "issue": "" if marks else "events",
        "usage": [10, 3, 7] if marks else None,
        "marks": marks,
    }


def fixture(*, absent=False, failed=False, direction=True):
    cases, roots = {}, {}
    for k, name in (("FV03", "checkoutservice"), ("FV07", "emailservice")):
        old = [[[name], "primary", "network"]]
        if k == "FV07":
            old.insert(0, [["currencyservice"], "primary", "cpu"])
        roots[k, "original", 1] = old
        ready = not absent or k != "FV07"
        targets = [name] if direction else []
        signal = (name, "network") if ready and direction else None
        cases[k] = {
            "original": old,
            "choices": {"slow": targets},
            "observed": {"usage": [100, 40, 9], "passed_to_grader": True},
            "eligible": ready,
            "decision": s.trial.audit.skip.decide(old, targets, signal),
            "connections": {
                "healthy": {name: {"fast": 12}} if ready else None,
                "incident": {name: {"slow": 11}},
            },
        }
    order = s.trial.reorder(
        [(k, "G") for k in cases if cases[k]["eligible"]], s.trial.SEED
    )
    reviews = {}
    for j, task in order.items():
        if failed and task == ["FV03", "G", 2]:
            reviews[j] = entry(None)
        else:
            reviews[j] = entry({"action": "保留"})
            roots[tuple(task)] = cases[task[0]]["original"]
    jobs = s.trial.reorder(roots, s.trial.SEED + 1)
    return {"cases": cases, "order": order}, {
        "reviews": reviews,
        "labels": [{"job": list(job), "roots": rows} for job, rows in roots.items()],
        "jobs": jobs,
        "grades": {j: entry(grade(task[0])) for j, task in jobs.items()},
    }


def replace(data, task, value):
    for j, job in data["jobs"].items():
        if job[: len(task)] == task:
            data["grades"][j] = entry(value)


def test_skip_both_success_and_usage():
    result = s.score(*fixture())
    json.dumps(result)
    assert result["advance"]
    assert result["cost"]["total"] == {
        "calls": 18,
        "recorded": 18,
        "input": 360,
        "output": 128,
        "cache": 130,
    }
    arms = result["groups"]
    assert arms["C"]["total"]["cost"]["calls"] == 0
    assert arms["C"]["stable"] == ["FV03", "FV07"]
    assert arms["T"] == arms["U"]
    assert arms["T"]["total"]["accepted"] == 4
    assert arms["T"]["by_copy"][1]["secondary"] == 1


def test_uncertain_mail_passes_but_skipping_forfeits_one_strict_mechanism():
    lock, data = fixture()
    uncertain = grade("FV07", mail="如实未定")
    replace(data, ["FV07", "original"], uncertain)
    replace(data, ["FV07", "G", 2], uncertain)
    result = s.score(lock, data)
    old = result["cases"]["FV07"]["original"]
    assert old["success"] == "yes" and old["strict"] == "no"
    assert old["causes"][1]["undecided"] == "yes"
    losses = result["groups"]["C"]["vs_full_T"]["lost"]
    assert losses["strict"] == [["FV07", 1]]
    assert losses["mechanism"] == [["FV07", 1, 2]]
    assert not losses["credit"] and not result["advance"]


def test_one_copy_side_loss_and_extra_count_even_when_neither_passes():
    lock, data = fixture()
    replace(data, ["FV07", "original"], grade("FV07", mail="-", extra=1))
    replace(data, ["FV07", "G", 1], grade("FV07", cpu=False))
    result = s.score(lock, data)
    changes = result["groups"]["C"]["vs_full_T"]
    assert changes["lost"]["position"] == [["FV07", 1, 2], ["FV07", 2, 2]]
    assert changes["lost"]["extra"] == [["FV07", 1], ["FV07", 2]]
    assert changes["regression"] == [["FV07", 2]]
    assert result["groups"]["T"]["vs_original"]["gain"] == [["FV07", 2]]
    assert not result["advance"]


def test_reject_changed_cpu_but_keep_other_copy():
    lock, data = fixture()
    for row in data["labels"]:
        if row["job"] == ["FV07", "G", 1]:
            row["roots"] = row["roots"][1:]
    replace(data, ["FV07", "G", 1], grade("FV07", cpu=False))
    result = s.score(lock, data)
    assert result["groups"]["T"]["take"]["FV07"] == [False, True]
    assert result["groups"]["all"]["vs_original"]["regression"] == [["FV07", 1]]
    assert result["advance"]


def test_rejecting_both_copies_is_not_validation():
    lock, data = fixture()
    for row in data["labels"]:
        if row["job"][:2] == ["FV07", "G"]:
            row["roots"] = row["roots"][1:]
    result = s.score(lock, data)
    assert result["checks"]["both_skipped"]
    assert not result["checks"]["accepted_each"] and not result["advance"]


def test_direct_comparator_takes_a_report_without_parseable_claims():
    lock, data = fixture()
    for row in data["labels"]:
        if row["job"] == ["FV03", "G", 2]:
            row["roots"] = None
    replace(data, ["FV03", "G", 2], grade("FV03", extra=1))
    groups = s.score(lock, data)["groups"]
    assert groups["T"]["take"]["FV03"] == [True, False]
    assert groups["all"]["vs_original"]["regression"] == [["FV03", 2]]


@pytest.mark.parametrize(
    "kwargs", [{"absent": True}, {"failed": True}, {"direction": False}]
)
def test_missing_or_no_direction_never_validates(kwargs):
    result = s.score(*fixture(**kwargs))
    assert not result["advance"]
    if kwargs.get("absent"):
        assert result["cost"]["reviews"]["calls"] == 2
        assert result["groups"]["T"]["sent"] == ["FV03"]
    if kwargs.get("failed"):
        assert result["cost"]["reviews"]["recorded"] == 3
        assert not result["checks"]["complete"]


def test_one_missing_grade_or_split_is_not_a_confirmed_gain():
    lock, data = fixture()
    replace(data, ["FV07", "G", 1, 1], None)
    replace(data, ["FV07", "G", 2, 2], grade("FV07", mail="-"))
    result = s.score(lock, data)
    assert not result["advance"]
    assert result["groups"]["T"]["total"]["missing"] == 1
    assert result["groups"]["T"]["total"]["split"] == 1
    assert result["groups"]["C"]["vs_full_T"]["gain"] == []
