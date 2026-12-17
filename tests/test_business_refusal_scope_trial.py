"""Join reported durations to the full display trial without exposing the lab mechanism."""

import json
from copy import deepcopy

import pytest
from test_business_refusal import trials

from experiments.business import refusal_scope_trial as trial
from triage import symptom_scope

BASE = {"rejected_ms": 244, "ok_ms": [245, 246, 247]}


def _shared():
    data = trials()
    # A second deliberately synthetic cohort. Keep the three relevant pages
    # identical and put the rejection strictly below the upper middle value.
    for arm, rows in data["trials"][0].items():
        if arm[2] == "1":
            rows[0]["http_ms"] -= 2
    return data


def test_equal_http_pages_do_not_imply_equal_intervention_effects():
    data = _shared()
    original = deepcopy(data)
    block = data["trials"][0]
    pages = [trial.transcript(trial.lab._http(block[k])) for k in trial.lab.EXPECTED]
    assert pages[0] == pages[1] == pages[2]
    for forbidden in (*trial.lab.EXPECTED, "slot_us", "own_us", "barrier_us"):
        assert forbidden not in json.dumps(pages)
    result = trial.compare(data)
    assert data == original
    assert result["total"]["preview"] == result["total"]["cases"] == 3
    assert result["total"]["reads"] == 5
    assert result["total"]["supported"] == 1
    for arm, row in result["by_intervention"].items():
        assert row["held"] == int(arm != "other_only")
        assert row["reads"] == (3 if arm == "other_only" else 1)


def test_rejection_tied_with_upper_middle_does_not_silently_leave_the_denominator():
    result = trial.compare(trials())["total"]
    assert result["cases"] == result["current_timing_note"] == 3
    assert result["rejected_below_upper"] == result["preview"] == result["reads"] == 0
    assert result["current_prompt"] == result["current_rank_based_draft"] == 0


def test_actual_current_monitor_keeps_timing_note_without_licensing_reclassification():
    raw = trial.transcript(BASE, template="current")
    assert "245.5" in raw["messages"][0]["content"]
    assert symptom_scope.monitor(raw)["card_refusals"] == 1
    assert trial._available(BASE) == (True, False)
    assert trial._choice(BASE)
    assert not trial._choice(BASE, template="arithmetic")
    assert not trial._choice(BASE, template="current")
    for i, call in enumerate(raw["tool_calls"]):
        assert call["result"]["data"] == raw["messages"][2 + 2 * i]["content"]


def test_number_format_is_not_the_only_reason_for_withholding_the_preview():
    base = {"rejected_ms": 244, "ok_ms": [246, 246, 246]}
    assert trial.transcript(base) == trial.transcript(base, template="arithmetic")
    assert trial._choice(base, template="arithmetic")
    assert not trial._choice(base, template="current")


@pytest.mark.parametrize(
    "bad",
    [
        {"slot_us": [0, 0, 0]},
        {"ok_ms": [250, 250]},
        {"rejected_ms": True},
        {"ok_ms": [246, 246, 1000]},
    ],
)
def test_no_extra_measurements_or_unknown_time_ranges_in_visible_inputs(bad):
    with pytest.raises(ValueError):
        trial.transcript({**BASE, **bad})
