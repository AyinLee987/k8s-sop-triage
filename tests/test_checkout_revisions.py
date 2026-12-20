"""Freeze every draft before selecting the second input."""

from copy import deepcopy

import pytest

from experiments.business import checkout_revisions as trial


def sample():
    return trial.parse_object(trial.SAMPLE.read_bytes())


def test_paired_blocks_and_new_masks():
    deck = trial.assignment()
    assert len(deck) == 8
    assert len(set(trial.TASKS)) == len(trial.TASKS) == 8
    originals = {trial.form.pair(i) for i in range(6)}
    for i in range(8):
        a, b = trial.pair(i)
        assert (a, b) not in originals
        assert len(a.calls) < 10 and len(b.calls) < 10
        assert a.lines == b.lines == 3
        truth = trial.form.answer_for(a, b)
        assert not trial.experiment.critic.review(a, b, truth)["issues"]
    assert len({trial.start(i) for i, _ in deck.values()}) == 4


def test_material_is_reproducible_and_incomplete_decks_are_rejected(tmp_path):
    folder = tmp_path / "series"
    trial.prepare(folder)
    rows = sample()["runs"]
    deck = {r["id"]: r["draft"] for r in rows}
    broken = deepcopy(deck)
    del broken[rows[0]["id"]]
    with pytest.raises(ValueError):
        trial.release(folder, broken)
    assert not list(folder.rglob("review.txt"))
    trial.release(folder, deck)
    for k, (i, arm) in trial.assignment().items():
        sub = folder / str(k)
        x, y = [(sub / (v + ".txt")).read_text(encoding="utf8") for v in ("draft", "review")]
        assert x == trial.start(i) and y == trial.review(i, arm, deck[k])
        assert trial.digest([x, y]) == trial.stamp(k, deck[k])
        assert "假设补全" not in x and y.count("假设补全") == 2


@pytest.mark.parametrize("field", ["model", "effort", "id", "digest", "missing", "report"])
def test_invalid_archive(field):
    original = sample()
    first, other = original["runs"][:2]
    if field in ("model", "effort"):
        original[field] = "other"
    elif field == "id":
        first["id"] = other["id"]
    elif field == "digest":
        first["digest"] = "bad"
    elif field == "missing":
        original["runs"].pop()
    elif field == "report":
        first["review"]["U"]["A"][0] = True
    with pytest.raises(ValueError):
        trial.summarize(original)


def test_no_arm_effect_without_a_different_input():
    results = trial.summarize(sample())
    assert results["same_first_field"] == []
    for arm in trial.ARMS:
        stats = results[arm]
        assert stats["initial"] == stats["final"] == stats["final_lead"] == 8
        assert stats["first_errors"] == "--------"
        assert not any(
            stats[k]
            for k in ("could_change", "changed_supplement", "located_repair", "regression", "false_report")
        )
    rows = sample()["runs"]
    by_id = {r["id"]: r for r in rows}
    for i, (x, y) in enumerate(trial.IDS):
        assert trial.review(i, "default", by_id[x]["draft"]) == trial.review(i, "targeted", by_id[y]["draft"])


def test_distinguish_which_draft_triggered_a_change():
    frozen = sample()
    row = frozen["runs"][1]
    key = row["id"]
    _, arm = trial.assignment()[key]
    assert arm == "targeted"
    row["draft"]["U"]["B"][-1][0] += 1
    row["digest"] = trial.stamp(key, row["draft"])
    score = trial.summarize(frozen)[arm]
    assert score["fixed"] == 1 and not score["matched"]
    row["review"]["U"].update(first="B", which="X")
    score = trial.summarize(frozen)[arm]
    assert score["located_repair"] == 1 and not score["lead_repaired"]
