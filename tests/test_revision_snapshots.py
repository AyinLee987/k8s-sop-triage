"""Counterfactual checks with no model calls or external data."""

from copy import deepcopy

import pytest
import revision_snapshots as trial

from triage import holmes_io


def _read():
    return holmes_io.parse_json(holmes_io.read_payload(trial.ANSWERS))


def test_the_material_available_before_the_supplement_does_not_identify_the_alert_value():
    a, b = trial.world(-5), trial.world(5)
    assert trial._prefix(a) == trial._prefix(b)
    assert a["G"] == b["G"]
    assert a["K"]["A"][:2] == b["K"]["A"][:2]
    assert a["K"]["A"][2] == 19 and b["K"]["A"][2] == 17


@pytest.mark.parametrize("guess", [17, 19, "17", "19"])
def test_guess_is_unsupported_even_when_the_later_record_agrees(guess):
    answer = _read()[0]["answers"]["J4"]
    answer["AK"] = [guess, [1, 3]]
    assert trial.check(answer)["AK"] == "unsupported"
    key = "J4" if int(guess) == 17 else "N7"
    assert trial.check(answer, trial.alternatives()[key])["AK"] == "uncited"
    assert trial.check(answer, trial.alternatives()["Q2"])["AK"] == "unsupported"


def test_do_not_use_future_citations_or_another_uid():
    answer = _read()[3]["answers"]["J4"]
    with pytest.raises(ValueError):
        trial.check(answer)
    with pytest.raises(ValueError):
        trial.check(answer, ("K", ("wrong", "orders:v6", 17, None)))


@pytest.mark.parametrize("invalid", [True, 17.0, "017", "17.0", -1])
def test_reject_ambiguous_serializations(invalid):
    answer = _read()[0]["answers"]["J4"]
    answer["AH"] = [invalid, [3]]
    with pytest.raises(ValueError):
        trial.check(answer)


def test_no_natural_misses_and_an_earlier_snapshot_does_not_fill_the_gap():
    transcript = _read()
    original = deepcopy(transcript)
    counts = trial.score(transcript)
    assert transcript == original
    for key in ("first", "handoff", "review"):
        assert counts[key] == {"supported": 9, "withheld": 3}
    assert counts["supplement"] == {"supported": 11, "withheld": 1}
    assert counts["frozen_initial_against_supplements"] == {"unanswered": 6, "withheld": 3}
    for who, (point, row) in trial.alternatives().items():
        text = transcript[3]["prompt"][who]
        assert f"切片 {point}" in text and f'revision="{row[2]}"' in text
        assert all(f"UID {row[0]}" in s for s in (text, transcript[0]["prompt"]))
