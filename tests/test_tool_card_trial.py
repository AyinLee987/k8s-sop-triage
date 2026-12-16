"""Authored examples and frozen, independently returned answers. No reviewer calls."""

import json
from collections import Counter
from hashlib import sha256

import pytest

from scripts import tool_card_trial as trial

# These are observations, not the answer key. Keep digests next to the answers.
_OBSERVED = {
    "basic": (
        "3fc33b389a34219f6be996a494538ec998ece11549c8b8b0b86cdb90e8b49873",
        ["U", "U", "U", "U", "J", "U", "S", "U", "U", "U", "U", "U"],
    ),
    "shape": (
        "9a35347c4f010ce5c32e78e56476a827ba10bdc8ca3ae97b00684f6447c1886b",
        ["S", "APN", "PN", "A", "C", "AP", "APN", "AR", "A", "J", "T", "L"],
    ),
    "source": (
        "9a44be0e4a88eba6d959613d8bd4df3ad2531489ccbe89b8e4fcb0e4638a9e11",
        ["L", "T", "PN", "A", "J", "APN", "C", "AP", "S", "APN", "A", "AR"],
    ),
}


@pytest.mark.parametrize("arm", trial._ARMS)
def test_observed_choices_remain_bound_to_the_complete_ordered_prompt(arm):
    digest, answers = _OBSERVED[arm]
    prompt = trial.prompt(arm)
    assert sha256(prompt.encode()).hexdigest() == digest
    assert sorted(trial._order(arm)) == list(range(12))
    assert trial.score(arm, answers) == {
        "exact": 2 if arm == "basic" else 12,
        "withheld": 10 if arm == "basic" else 0,
        "wrong": 0,
    }
    cases = [json.loads(line) for line in prompt.splitlines()[1:]]
    assert len(cases) == 12
    assert (
        all(set(row).isdisjoint({"edits", "key", "answer", "action", "params", "data"}) for row in cases)
        if arm != "source"
        else all(set(row) == {"name", "params", "data"} for row in cases)
    )
    if arm == "basic":
        assert Counter(r["diagnostic"] for r in cases) == {
            "jq_index": 6,
            "jq_iterate": 1,
            "columns": 3,
            "selector": 1,
            "jq_syntax": 1,
        }


def test_every_arm_covers_the_same_cases_and_no_preview_is_an_answer_key(monkeypatch):
    assert len({tuple(trial._order(a)) for a in trial._ARMS}) == 3
    original = trial._examples()
    before = [trial.prompt(a) for a in trial._ARMS]
    monkeypatch.setattr(trial, "_examples", lambda: tuple(("U", record) for _, record in original))
    assert [trial.prompt(a) for a in trial._ARMS] == before


def test_exact_sets_include_secondary_fields_but_not_order_or_duplicate_letters():
    choices = _OBSERVED["shape"][1].copy()
    choices[1] = "NPA"
    assert trial.score("shape", choices)["exact"] == 12
    choices[1] = "AP"
    choices[-1] = "U"
    assert trial.score("shape", choices) == {"exact": 10, "withheld": 1, "wrong": 1}
    for item in ("", True, 1, "QU", "AU", "ANPP", "unknown", "AP N", None):
        choices[1] = item
        with pytest.raises(ValueError):
            trial.score("shape", choices)
    with pytest.raises(ValueError):
        trial.score("source", choices[:-1])
    with pytest.raises(ValueError):
        trial.score("other", choices)


def test_reproduce_observation_without_contacting_a_reviewer(capsys):
    trial.main(["basic"])
    assert capsys.readouterr().out == trial.prompt("basic") + "\n"
    trial.main(["basic", "--answers", json.dumps(_OBSERVED["basic"][1])])
    assert json.loads(capsys.readouterr().out) == {"exact": 2, "wrong": 0, "withheld": 10}
    with pytest.raises(SystemExit):
        trial.main(["basic", "--answers", "[]"])
