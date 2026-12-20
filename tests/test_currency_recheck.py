import pytest

from experiments.business import currency_recheck as trial
from triage.holmes_io import parse_object


def fixture():
    return parse_object(trial.SAMPLE.read_bytes())


def test_replay_protocol(tmp_path):
    out = tmp_path / "sealed"
    trial.prepare(out)
    assert len(list(out.iterdir())) == 24
    for i, r in enumerate(trial.rows()):
        a, b, c = [trial.materials(i, arm, r) for arm in trial.ARMS]
        assert a["start"] == b["start"] == c["start"]
        assert "补充实测" not in a["review"]
        assert "补充实测" in b["review"] and "请特别核对" not in b["review"]
        marker = f"请特别核对回执 {trial.names(i)['count']}"
        assert marker in c["review"]
        assert b["review"].split(trial._FORMAT)[0] == c["review"].split(marker)[0]
        for k, (case, arm) in trial.assignment().items():
            if case == i:
                m = trial.materials(i, arm, dict(r, mode="secret", zone="secret", adjacent=None, seen=None))
                for name, v in m.items():
                    assert (out / str(k) / (name + ".txt")).read_text(encoding="utf8") == v


def test_qualified_repair_needs_prior_exclusion_and_matching_receipt():
    r = trial.rows()[0]
    ids = trial.names(0)
    base = {"lead": "B", "keep": "BQ", "drop": {"H": ids["pair"], "R": ids["direct"]}}
    cautious = trial.decision(0, "read", r, base, final=False)
    assert cautious["exact"] and cautious["priority_error"] and not cautious["missed"]
    misuse = dict(base, keep="B", drop=dict(base["drop"], Q=ids["count"]))
    error = trial.decision(0, "read", r, misuse, final=False)
    assert error["count_misuse"] and error["missed"]
    restored = dict(base, fix=ids["count"])
    final = trial.decision(0, "read", r, restored, final=True)
    assert trial.changes(0, error, final, restored)["qualified_repair"]
    assert not trial.changes(0, cautious, final, restored)["qualified_repair"]
    assert not trial.changes(0, error, final, dict(restored, fix=ids["pair"]))["qualified_repair"]
    assert not trial.changes(0, error, error, restored)["qualified_repair"]
    assert not trial.decision(0, "window", r, restored, final=True)["exact"]


@pytest.mark.parametrize(
    "bad",
    [
        {"fix": True},
        {"fix": "z"},
        {"keep": "BB"},
        {"lead": "R"},
        {"lead": False},
        {"lead": []},
        {"drop": {}},
        {"drop": {"H": "z", "R": "g"}},
        {"drop": {"H": "mmm", "R": "g"}},
        {"keep": "BQH"},
        {"other": 0},
    ],
)
def test_reject_invalid_answer(bad):
    d = {"keep": "BQ", "lead": "B", "drop": {"H": "m", "R": "g"}, "fix": 0}
    with pytest.raises(ValueError):
        trial.decision(0, "read", trial.rows()[0], dict(d, **bad), final=True)


def test_reject_changed_trial():
    data = fixture()
    for bad in (
        dict(data, model="other"),
        dict(data, runs=data["runs"][:-1]),
        dict(data, runs=data["runs"][1:] + [data["runs"][1]]),
    ):
        with pytest.raises(ValueError):
            trial.evaluate(bad)
    data["runs"][0]["material"] = "new"
    with pytest.raises(ValueError):
        trial.evaluate(data)


def test_replay_scores():
    result = trial.summarize(fixture())
    assert not result["continue_pointing"]
    for arm, score in result["scores"].items():
        assert score["first"]["exact"] == score["last"]["exact"] == 8
        assert (
            score["first"]["missed"] == score["last"]["missed"] == score["changes"]["qualified_repair"] == 0
        )
        assert score["first"]["resolved"] == 3
        assert score["first"]["priority_error"] == 3
        assert score["changes"]["loss"] == score["changes"]["priority_harmed"] == 0
        assert score["last"]["resolved"] == (3 if arm == "read" else 8)
        assert score["changes"]["priority_corrected"] == (0 if arm == "read" else 3)
    assert result["window_vs_point"]["controls"]["both"] == 7
