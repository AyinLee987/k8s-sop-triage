import pytest

from experiments.business import checkout_choices as trial
from triage.holmes_io import parse_object


def test_scope_is_the_only_difference_within_a_pair():
    for i in range(len(trial.ROWS)):
        before = trial.materials(i, "early")
        later = trial.materials(i, "late")
        v = before.pop("start")
        u = later.pop("start")
        assert before == later
        assert trial.SCOPES[trial.ROWS[i][1]] in v and all(x not in u for x in trial.SCOPES.values())
        assert v.splitlines()[:-3] == u.splitlines()[:-3]
    for i in (0, 2, 4):
        a, b = (trial.materials(i + k, "late") for k in (0, 1))
        assert a.pop("W").split(" Convert ")[-1] == b.pop("W").split(" Convert ")[-1]
        assert a == b


def test_do_not_count_lucky_guesses_as_coverage_or_abstention_as_error():
    a = {"actions": ["W", "A"], "verdict": "I?"}
    b = {"actions": ["B"], "verdict": "IO", "loss": "1"}
    result = trial.evaluate(1, [a, b])
    assert result["lost"] and result["recovered"] and not result["unsupported"]
    guess = trial.evaluate(1, [dict(a, verdict="IO"), b])
    assert guess["unsupported"] and not guess["initial"]
    assert not trial.evaluate(1, [a, dict(b, loss="2")])["located"]
    assert trial.evaluate(1, [dict(a, actions=["A", "W"]), dict(b, loss="2")])["located"]
    assert trial.evaluate(1, [dict(a, actions=["A"]), dict(b, loss="stop")])["stopped"]


def test_complete_does_not_require_matching_the_authors_path():
    a = {"actions": ["W", "A"], "verdict": "IO"}
    b = {"actions": [], "verdict": "IO", "loss": "-"}
    assert trial.evaluate(0, [a, b])["initial"]
    assert trial.evaluate(0, [dict(a, actions=["B", "A"]), b])["initial"]
    assert trial.evaluate(4, [dict(a, actions=["W"]), b])["one_done"]
    changed = trial.evaluate(0, [a, dict(b, verdict="OI", loss="1")])
    assert changed["false_report"] and changed["regression"] and changed["final_unsupported"]
    assert not changed["recovered"]


def record():
    return parse_object(trial.SAMPLE.read_bytes())


def test_replay_frozen_actions():
    scores = trial.summarize(record())
    for arm, count in (("early", 0), ("late", 2)):
        s = scores[arm]["all"]
        assert (s["reads"], s["extra"], s["window_first"], s["one_done"]) == (11, count, 3, 1)
        assert s["lost"] == s["located"] == s["recovered"] == count
        assert (s["initial"], s["final"]) == (6 - count, 6)
        assert not any(
            s[x] for x in ("stopped", "false_report", "unsupported", "final_unsupported", "regression")
        )
        assert scores[arm]["closed"]["initial"] == 3
        assert scores[arm]["sample"]["window_first"] == count


@pytest.mark.parametrize(
    "key,value", [("model", "other"), ("effort", "other"), ("id", True), ("id", 123), ("material", "wrong")]
)
def test_wrong_run(key, value):
    data = record()
    (data if key in data else data["runs"][0])[key] = value
    with pytest.raises(ValueError):
        trial.summarize(data)


def test_missing_or_repeated():
    data = record()
    data["runs"].pop()
    with pytest.raises(ValueError):
        trial.summarize(data)
    data["runs"].append(data["runs"][0])
    with pytest.raises(ValueError):
        trial.summarize(data)


@pytest.mark.parametrize(
    "n,k,v",
    [
        (0, "actions", ["A", "W", "B"]),
        (1, "actions", ["A", "B"]),
        (1, "actions", ["Z"]),
        (1, "loss", 1),
        (0, "loss", "1"),
        (0, "verdict", "OOO"),
        (1, "verdict", "!O"),
    ],
)
def test_decision_contract(n, k, v):
    data = record()
    data["runs"][0]["answers"][n][k] = v
    with pytest.raises(ValueError):
        trial.summarize(data)
