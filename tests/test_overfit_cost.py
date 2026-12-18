"""The simulated and matrix dose paths enforce the same stop threshold, without paid calls."""

from decimal import Decimal

import pytest
from sop_overfit_cost_replay import trial


@pytest.mark.parametrize("backend", ["fake", "real"])
@pytest.mark.parametrize("mode", ["zero", "no_calls"])
def test_no_client_or_environment_for_a_disabled_study(backend, mode):
    row = trial(backend, mode)
    assert not any(row.values())


@pytest.mark.parametrize("backend", ["fake", "real"])
@pytest.mark.parametrize(
    ("mode", "sent", "price"),
    [
        ("first", 1, "0.00042"),
        ("inside", 1, "0.00042"),
        ("tiny", 3, "0.000000033"),
        ("across", 3, "0.00126"),
        ("normal", 4, "0.00168"),
        ("mixed", 4, "0.00168"),
    ],
)
def test_check_before_every_call_including_within_one_investigation(backend, mode, sent, price):
    row = trial(backend, mode)
    assert row["status"] == row["unknown"] == row["unpriced"] == 0
    assert row["clients"] == row["bills"] == 1
    assert row["sent"] == row["billed"] == sent
    assert row["records"] == (8 if mode == "mixed" else sent)
    assert row["stopped"] == int(mode == "inside")
    assert Decimal(row["known"]) == Decimal(price)
    assert row["injections"] == row["resets"] == (row["records"] if backend == "real" else 0)
    if backend == "real" and sent == 1:
        assert row["lifecycle"] == 1


@pytest.mark.parametrize("backend", ["fake", "real"])
@pytest.mark.parametrize("mode", ["retry", "unknown"])
def test_incomplete_receipt_stops_before_retry_or_next_injection(backend, mode):
    row = trial(backend, mode)
    assert row["status"] == row["unknown"] == row["unpriced"] == 1
    assert row["records"] == row["sent"] == row["billed"] == row["stopped"] == 1
    assert row["injections"] == row["resets"] == int(backend == "real")
    assert Decimal(row["known"]) == (Decimal("0.00012") if mode == "unknown" else 0)


@pytest.mark.parametrize("backend", ["fake", "real"])
def test_rule_only_has_no_model_inputs_or_ledger(backend):
    row = trial(backend, "rule", extra_env={"PRICE_INPUT_PER_M": "invalid"})
    assert row["records"] == 4 and not row["status"]
    assert row["sent"] == row["clients"] == row["bills"] == 0


def test_reset_failure_is_preserved_even_after_cost_stop():
    row = trial("real", "unknown", reset_failure=True)
    assert row["status"] == 2
    assert row["injections"] == row["resets"] == row["records"] == row["unknown"] == 1


@pytest.mark.parametrize("backend", ["fake", "real"])
@pytest.mark.parametrize(
    "override",
    [
        {"max_cost": -1},
        {"max_cost": float("inf")},
        {"max_cost": float("nan")},
        {"reps": 0},
        {"doses": "0,-1"},
        {"doses": "x"},
        {"doses": "2,2"},
        {"arms": "other"},
        {"arms": "text,text"},
        {"arms": "code,"},
    ],
)
def test_invalid_configuration_is_rejected_before_running(backend, override):
    with pytest.raises(SystemExit):
        trial(backend, "normal", options=override)


@pytest.mark.parametrize(
    "entry",
    [
        {"PRICE_INPUT_PER_M": "nan"},
        {"PRICE_OUTPUT_PER_M": "-1"},
        {"PRICE_INPUT_PER_M": "text"},
        {"PRICE_OUTPUT_PER_M": "inf"},
        {"BUDGET_MAX_MODEL_CALLS": "-1"},
        {"BUDGET_PER_CALL_TIMEOUT": "0"},
    ],
)
def test_bad_prices_or_budget_block_the_matrix_path(entry):
    with pytest.raises(SystemExit):
        trial("real", "normal", extra_env=entry)
