"""No amount of reading a method policy can reveal the connection option."""

from copy import deepcopy

import pytest
from test_cart_attempt import panel

from experiments.business import cart_attempt_signals as signals


def example():
    rows = []
    observations = panel()
    for i in (0, 8):
        extra = deepcopy(observations[i + 4])
        extra["Case"] = "both"
        for j, (obs, events) in enumerate(
            zip(
                [*observations[i : i + 8], extra],
                ("H", "TH", "TTH", "TTT", "H", "T", "T", "TTT", "H"),
                strict=True,
            )
        ):
            rows.append(
                {
                    "Observed": obs,
                    "Signals": {
                        "Responses": ["HT" if s == "H" else "T" for s in events],
                        "PolicyMax": 3,
                        "RetriesUnavailable": j != 7,
                        "DisableOption": j in (5, 8),
                    },
                }
            )
    return rows


def test_repeated_failure_factors_cross_with_constant_method_policy(monkeypatch):
    monkeypatch.setattr(signals, "capture", lambda _: example())
    monkeypatch.setattr(signals.cart_attempt, "capture", lambda _: panel())
    results = signals.run(None, 3)
    assert results["conditions_each"] == 18
    for mode in ("unary", "stats"):
        assert results["modes"][mode] == {
            "factorial_attempts": [3, 1, 1, 1],
            "single_failures": 3,
            "ambiguous": {
                "previous_signals": 3,
                "plus_method_config": 3,
                "plus_response_events": 2,
                "plus_dial_option": 2,
                "both_probes": 0,
            },
        }


@pytest.mark.parametrize(
    "i,key,value",
    [
        (0, "Responses", ["T"]),
        (2, "Responses", ["HT", "T", "T"]),
        (2, "Responses", ["HT"]),
        (4, "DisableOption", True),
        (8, "DisableOption", False),
        (8, "Responses", ["T"]),
        (5, "DisableOption", 1),
        (6, "PolicyMax", 3.0),
        (7, "RetriesUnavailable", True),
        (9, "Header", {"x-fixture": "marker"}),
        (14, "PolicyMax", None),
    ],
)
def test_mismatched_observations_fail_closed(i, key, value):
    rows = example()
    rows[i]["Signals"][key] = value
    with pytest.raises(ValueError):
        signals.validate(rows)


def test_reject_carryover_unknown_fields_and_swapped_conditions():
    rows = example()
    rows[2], rows[1] = rows[1], rows[2]
    leak = example()
    leak[0]["Details"] = "private"
    for bad in (rows, example()[:-1], leak):
        with pytest.raises(ValueError):
            signals.validate(bad)


def test_do_not_silently_accept_changed_legacy_observations(monkeypatch):
    rows = example()
    rows[0]["Observed"]["HTTP"] = 500
    monkeypatch.setattr(signals, "capture", lambda _: rows)
    monkeypatch.setattr(signals.cart_attempt, "capture", lambda _: panel())
    with pytest.raises(ValueError):
        signals.run(None, 1)
