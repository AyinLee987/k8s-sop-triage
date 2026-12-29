"""Invariant checks for scorer reuse and comparisons between runs."""

import pytest

from scripts import handoff_evidence_score as s


def synthetic(design):
    return {
        k: {"issue": "", "usage": [1, 1, 0], "marks": {"first": 0, "quotes": []}}
        for k in design
    }


def test_repeat_matches_identical_scores_on_same_papers():
    prior = s.scoring.score(synthetic(s.trial.prior.design()))
    current = s.score(synthetic(s.trial.design()))
    for record in s.compare(prior, current):
        assert not record["changes"]
        assert record["paired"]["known"] == {
            "gain": [],
            "regression": [],
            "same": 27,
            "invalid": [],
        }
    for p, c in zip(prior["reads"], current["reads"], strict=True):
        assert all(p["totals"][k]["F"] == c["totals"][k]["F"] for k in c["totals"])
        assert "new" not in c["totals"]


def test_flip_and_missing_pairs():
    prior = s.scoring.score(synthetic(s.trial.prior.design()))
    design = s.trial.design()
    rows = synthetic(design)
    for k, (key, arm, rep) in design.items():
        if arm == "F" and rep == 1 and key == "H22":
            rows[k]["marks"] = {"first": 3, "quotes": [[3, "cause", 0, 2]]}
        if arm == "F" and rep == 2 and key == "H22":
            rows[k] = {"marks": None, "issue": "events", "usage": None}
    current = s.score(rows)
    first, second = s.compare(prior, current)
    assert first["changes"] == first["paired"]["known"]["gain"] == ["H22"]
    assert second["paired"]["known"]["invalid"] == ["H22"]
    assert second["changes"] == []


def test_repeated_job_rejected():
    jobs = s.trial.design()
    jobs["002"] = jobs["001"]
    truth, groups = s.scoring.labels()
    groups.pop("new")
    targets = {k: v for k, v in truth.items() if k in groups["old"]}
    with pytest.raises(ValueError):
        s.scoring.evaluate(
            synthetic(jobs), jobs, targets, groups, s.ARMS, s.trial.PAIRS, ("old",)
        )


def test_locked_264_trials_and_plot():
    from scripts import handoff_evidence_plot as plot

    data = s.check()
    assert data["cost"]["valid"] == 264
    for i, r in enumerate(data["reads"]):
        scores = r["totals"]["old"]
        assert scores["E"]["known"][0] - scores["F"]["known"][0] == 4
        assert scores["G"]["lost"] == 0
        assert scores["G"]["moved"] == (6, 8)[i]
        assert scores["EG"]["known"] == [20, 27]
        assert len(data["drift"][i]["changes"]) == (7, 8)[i]
        for arm in ("G", "EG"):
            assert all(
                r["results"][arm][k]["action"] == []
                for k in ("H12", "H34", "N002", "N003", "N005")
            )
    assert plot.chart(data, s.scoring.check()) == plot.FILE.read_text(encoding="utf8")
