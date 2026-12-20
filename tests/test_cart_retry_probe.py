"""Check an entire matched request before handing out a single observed field."""

from contextlib import contextmanager
from itertools import product

import pytest
from test_cart_attempt_signals import example

from experiments.business import cart_retry_probe as lab
from experiments.business.cart_retry_probe import Conditions

CASES = {
    "three.open": (3, "open", 3, 500),
    "once.open": (1, "open", 2, 200),
    **{
        duration + "." + label: (i, label, 1, 500)
        for duration in ("three", "once")
        for label, i in (("committed", 4), ("disabled", 5), ("both", 8))
    },
}


def sample(trial):
    idx, case, _, _ = CASES[trial.selection]
    row = example()[idx]
    row["Observed"]["Case"] = case
    return row


def test_separate_invocations_for_both_failure_durations(monkeypatch):
    issued = []

    @contextmanager
    def fixture(source, name, *, retry_probe):
        assert name == "TestCartRetryProbe"
        issued.append(retry_probe)
        yield None, retry_probe

    def read(selection, name, prefix):
        assert name == "TestCartRetryProbe"
        assert prefix == "CART_RETRY_PROBE "
        return sample(next(t for t in trials if t.selection == selection))

    trials = [Conditions(*flags) for flags in product((False, True), repeat=3)]
    monkeypatch.setattr(lab.catalog_path, "_run_fixture", fixture)
    monkeypatch.setattr(lab.catalog_path, "_read_result", read)
    results = lab.run(None, 2)
    assert len(issued) == 16 and all(issued.count(s) == 2 for s in CASES)
    assert results["conditions"] == {
        key: {"attempts": attempts, "http": status} for key, (_, _, attempts, status) in CASES.items()
    }


@pytest.mark.parametrize("flags", list(product((False, True), repeat=3)))
@pytest.mark.parametrize(
    "part,key,bad",
    [
        ("Observed", "Case", "secret"),
        ("Observed", "HTTP", 201),
        ("Observed", "Admitted", True),
        ("Observed", "Entered", 1.0),
        ("Observed", "SpanForArrival", [2]),
        ("Observed", "Previous", ["0"]),
        ("Observed", "Spans", []),
        ("Signals", "PolicyMax", 3.0),
        ("Signals", "RetriesUnavailable", 1),
        ("Signals", "Responses", ["H"]),
        ("Signals", "DisableOption", 0),
    ],
)
def test_no_partial_or_unmatched_evidence(flags, part, key, bad):
    trial = Conditions(*flags)
    row = sample(trial)
    lab.validate(trial, row)
    row[part][key] = bad
    with pytest.raises(ValueError):
        lab.validate(trial, row)


@pytest.mark.parametrize("selection", (None, True, "", [], "once.committed ", "once.payment", "once.both\n"))
def test_runner_only_accepts_experiment_conditions(selection):
    with (
        pytest.raises(ValueError, match="invalid retry probe"),
        lab.catalog_path._run_fixture(None, "TestCartRetryProbe", retry_probe=selection),
    ):
        pytest.fail()


def test_no_controls_for_legacy_fixture():
    with (
        pytest.raises(ValueError, match="unexpected retry probe"),
        lab.catalog_path._run_fixture(None, "TestCartAttempts", retry_probe="three.both"),
    ):
        pytest.fail()


@pytest.mark.parametrize("value", [0, -1, 11, True, "1", None, 1.0])
def test_reject_invalid_repeat_count(value):
    with pytest.raises(ValueError):
        lab.run(None, value)


@pytest.mark.parametrize("value", [0, 1, "1", None, []])
def test_strict_boolean_conditions(value):
    with pytest.raises(ValueError):
        Conditions(value, False, True)


def test_reject_mismatched_failure_duration_when_observable():
    with pytest.raises(ValueError):
        lab.validate(Conditions(True, False, False), sample(Conditions(False, False, False)))
