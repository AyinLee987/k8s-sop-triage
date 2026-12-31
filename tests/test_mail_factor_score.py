import json

import pytest

from scripts import mail_factor_score as s


@pytest.fixture(autouse=True)
def rubric(monkeypatch):
    monkeypatch.setattr(
        s.paired.trial.judge,
        "_truth",
        lambda _: [
            {"decidable": True},
            {"decidable": False},
        ],
    )


def row(mark):
    return {
        "issue": "" if mark else "events",
        "marks": mark,
        "usage": [100, 20, 80] if mark else None,
    }


def grade(mail="对", *, extra=0, cpu=True):
    return {
        "causes": [["对", "对"] if cpu else ["错", "-"], ["对", mail]],
        "success": not extra and cpu and mail in ("对", "如实未定"),
        "strict": not extra and cpu and mail == "对",
        "extra": extra,
    }


def fixture(failed=None):
    order = {a + str(i): [a, i] for a in s.ARMS for i in (1, 2)}
    data = {k: {} for k in ("reviews", "jobs", "grades", "reason_jobs", "reasons")}
    for name, job in order.items():
        exact = job[0] in "GT"
        data["reviews"][name] = row(
            None
            if failed == name
            else {
                "exact": exact,
                "lines": [129, 130] if exact else [67, 67],
                "section": not exact,
                "located": True,
                "action": "改判",
                "refs": [],
            }
        )
    for name, job in {"original": ["original", 1], **order}.items():
        if name == failed:
            continue
        for j in (1, 2):
            idx = name + str(j)
            data["jobs"][idx] = [*job, j]
            data["grades"][idx] = row(grade("对" if job[0] in "PG" else "如实未定"))
            if name != "original":
                data["reason_jobs"][idx] = [*job, j]
                data["reasons"][idx] = row(
                    {
                        "boundary": True,
                        "withdraw": True,
                        "supported": True,
                        "invented": False,
                    }
                )
    return {"order": order}, data


def test_factorial_contrasts_distinguish_location_and_answer():
    result = s.score(*fixture())
    json.dumps(result)
    assert result["advance"]
    assert result["original"]["mail"]["undecided"] == "yes"
    assert (
        result["original"]["success"] == "yes" and result["original"]["strict"] == "no"
    )
    assert result["groups"]["G"]["gain"] == [1, 2]
    assert result["groups"]["P"]["stable"]["strict"]
    assert not result["groups"]["P"]["stable"]["corrected"]
    assert result["groups"]["T"]["stable"]["exact"]
    assert not result["groups"]["T"]["stable"]["corrected"]
    assert result["groups"]["A"]["counts"]["section"] == 2
    assert set(result["comparisons"]) == {"B_A", "P_B", "T_B", "G_P", "G_T"}
    assert result["comparisons"]["G_P"]["delta"]["strict"] == 0
    assert result["comparisons"]["G_P"]["delta"]["corrected"] == 2
    assert result["cost"]["total"] == {
        "calls": 52,
        "valid": 52,
        "input": 5200,
        "output": 1040,
        "cache": 4160,
        "unknown": 0,
    }


@pytest.mark.parametrize("flag", s.REASONS)
def test_one_reason_disagreement_blocks_correction(flag):
    lock, data = fixture()
    vote = data["reasons"]["G21"]["marks"]
    vote[flag] = not vote[flag]
    result = s.score(lock, data)
    assert result["groups"]["G"]["copies"][1]["reason_split"] == [flag]
    assert result["groups"]["G"]["counts"]["corrected"] == 1
    assert not result["advance"]


@pytest.mark.parametrize("arm", ["A", "B"])
def test_simple_control_already_works(arm):
    lock, data = fixture()
    for i in "12":
        data["reviews"][arm + i]["marks"].update(
            exact=True, section=False, lines=[129, 130]
        )
        for j in "12":
            data["grades"][arm + i + j] = row(grade())
    result = s.score(lock, data)
    assert not result["advance"] and result["groups"][arm]["stable"]["corrected"]


def test_cpu_position_loss_extra_and_split_are_separate():
    lock, data = fixture()
    data["grades"]["G11"] = data["grades"]["G12"] = row(grade(extra=1, cpu=False))
    data["grades"]["G22"] = row(grade("如实未定"))
    result = s.score(lock, data)
    a, b = result["groups"]["G"]["copies"]
    assert a["vs_original"]["success"] == a["vs_original"]["cpu_position"] == "loss"
    assert a["vs_original"]["extra_added"]
    assert b["grade"]["strict"] == "split"
    assert result["comparisons"]["G_T"]["delta"]["strict"] is None
    assert not result["advance"]


@pytest.mark.parametrize("both", [False, True])
def test_original_changed_or_disputed_blocks_followup(both):
    lock, data = fixture()
    data["grades"]["original1"] = row(grade())
    if both:
        data["grades"]["original2"] = row(grade())
    result = s.score(lock, data)
    assert not result["advance"]


@pytest.mark.parametrize("stage", ["grades", "reasons", "reviews"])
def test_missing_control_never_counts_as_valid(stage):
    lock, data = fixture("A1" if stage == "reviews" else None)
    if stage != "reviews":
        data[stage]["A12"] = row(None)
    result = s.score(lock, data)
    assert not result["advance"]
    assert result["groups"]["A"]["counts"]["missing"] == 1
    assert result["cost"]["total"]["calls"] == (48 if stage == "reviews" else 52)
    assert result["cost"][stage]["unknown"] == 1
