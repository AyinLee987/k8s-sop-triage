import pytest

from experiments.business import checkout_self_review as trial
from triage.holmes_io import parse_object


def fixture():
    return parse_object(trial.SAMPLE.read_bytes())


def test_packet_assignment():
    for i in range(len(trial.TASKS)):
        a, b = [trial.material(i, arm) for arm in trial.ARMS]
        assert a["start"] == b["start"]
        assert a["review"] == trial._REVIEW + "\n\n" + trial._FORMAT
        assert b["review"].startswith(trial._REVIEW)
        assert "可分摊类别" in b["review"] and b["review"].endswith(trial._FORMAT)
        assert not any(k in str(b) for k in ("TASKS", "correct", "profile", "answer"))
    assert " 或 " in trial.material(5, "layout")["review"]


def test_reported_range_and_final_selection_are_distinct():
    assert [trial.answer(i)["C"] for i in range(6)] == ["?", "X", "P", "?", "P", "Q"]
    assert trial.answer(0)["B"][2] == [-134, 134]
    assert trial.answer(1)["B"][-1] == [120, 160]
    assert trial.answer(5)["B"][1:3] == [[-167, -66], [-54, 47]]


def test_locating_an_error_requires_every_wrong_class_in_the_earliest_field():
    draft = trial.answer(1)
    draft["A"][1] = 0
    draft["A"][4] = -2
    draft["B"][-1] = [125, 165]
    assert trial.errors(1, draft) == {"A": {"P", "H"}, "B": {"X"}}
    correct = dict(trial.answer(1), first="A", which="HP")
    assert trial.evaluate(1, draft, correct)["located_repair"]
    for which, first in [("P", "A"), ("X", "B"), ("PHF", "A")]:
        outcome = trial.evaluate(1, draft, dict(correct, first=first, which=which))
        assert outcome["fixed"] and not outcome["located_repair"]
    worse = trial.evaluate(1, draft, dict(correct, C="-"))
    assert worse["matched"] and not worse["located_repair"]
    assert trial.evaluate(1, trial.answer(1), correct)["false_report"]


def test_answer_only_mistake():
    a = trial.answer(0)
    assert trial.evaluate(0, dict(a, C="-"), dict(a, first="C", which="-"))["located_repair"]


@pytest.mark.parametrize(
    "field,bad",
    [
        ("A", [True] * 5),
        ("B", [[0, 0]] * 5),
        ("C", "PX?"),
        ("C", "PP"),
        ("C", None),
        ("first", "D"),
        ("which", "?"),
        ("which", "XX"),
        ("extra", "x"),
    ],
)
def test_invalid_submission(field, bad):
    updated = dict(trial.answer(1), first="-", which="-")
    updated[field] = bad
    with pytest.raises(ValueError):
        trial.errors(1, updated, True)


def test_frozen_review():
    scores = trial.summarize(fixture())
    assert scores["same_step"] == []
    assert scores["read"]["first_errors"] == "-B----"
    assert scores["layout"]["first_errors"] == "------"
    assert scores["read"]["located_repair"] == 1
    for arm in trial.ARMS:
        assert scores[arm]["initial_lead"] == scores[arm]["final_lead"] == scores[arm]["final"] == 6
        assert not scores[arm]["regression"] and not scores[arm]["false_report"]


@pytest.mark.parametrize("variant", ["repeat", "material", "model", "missing", "turn"])
def test_no_partial_or_mixed_records(variant):
    data = fixture()
    a, b, *_ = data["runs"]
    if variant == "repeat":
        b["id"] = a["id"]
    if variant == "material":
        a["material"] = "0" * 64
    if variant == "model":
        data["model"] = "different"
    if variant == "missing":
        data["runs"].pop()
    if variant == "turn":
        a["answers"].reverse()
    with pytest.raises(ValueError):
        trial.summarize(data)
