"""Synthetic reconciliation is independent of benchmark generators, hidden labels and model outputs."""

from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

from experiments.business.amount_monitor import publish, replay
from triage.amount_monitor import CHECKS, MAX_CENTS, STATES, Observation, Reconciler, cents, render

ROOT = Path(__file__).resolve().parents[1]


def row(index=1, **changes):
    return {
        "sku": "SYNTH00001",
        "order": index,
        "unit": 517,
        "quantity": 2,
        "shipping": 200,
        "order_unit": 517,
        "order_shipping": 200,
        "cart": 1234,
        "receipt": 1234,
        "charge": 1234,
        **changes,
    }


def collect(*rows):
    ledger = Reconciler()
    for entry in rows:
        ledger.observe("synthetic", entry)
    return ledger.summary()


def test_matching_zero_prices_and_equal_amounts_across_scopes_are_not_duplicates():
    zero = row(unit=0, shipping=0, order_unit=0, order_shipping=0, cart=0, receipt=0, charge=0)
    ledger = Reconciler()
    for scope in ("x", "y"):
        ledger.observe(scope, row())
        ledger.observe(scope, row(2))
        ledger.observe(scope, {**zero, "order": 3})
    for _ in range(2):
        summary = ledger.summary()
        assert summary["verdict"] == "ok" and summary["orders"] == 6 and not summary["duplicates"]
        assert all(c["match"] == 6 for c in summary["checks"].values())


@pytest.mark.parametrize(
    "value",
    [
        False,
        True,
        None,
        517.0,
        "517",
        -1,
        MAX_CENTS + 1,
        [517, 517],
        {"currency": "USD", "units": 5, "nanos": 170000001},
        {"currency": "USD", "units": 5, "nanos": 1000000000},
        {"currency": "USD", "units": 5, "nanos": -1},
        {"currency": "EUR", "units": 5, "nanos": 170000000},
    ],
)
def test_never_round_coerce_or_assume_missing_money_is_zero(value):
    assert cents(value) is None
    summary = collect(row(charge=value))
    assert summary["checks"]["charge_quote"]["unknown"] == 1
    assert summary["verdict"] == "unknown" and not summary["complete"]


def test_same_key_duplicate_normalizes_exact_cents_but_conflicts_quarantine():
    same = row(unit={"currency": "USD", "units": 5, "nanos": 170000000})
    duplicate = collect(row(), same)
    assert duplicate["verdict"] == "ok" and duplicate["orders"] == duplicate["duplicates"] == 1
    for entries in ((row(), row(charge=1)), (row(charge=1), row())):
        summary = collect(*entries, row())
        assert summary["verdict"] == "unknown"
        assert (
            summary["orders"] == summary["conflicts"] == summary["incomplete"] == summary["duplicates"] == 1
        )
        assert all(c["unknown"] == 1 for c in summary["checks"].values())


@pytest.mark.parametrize(
    "override",
    [
        {"charge_count": 2},
        {"charge_count": True},
        {"charge_count": 0},
        {"quantity": 0},
        {"quantity": 11},
        {"quantity": 2.0},
        {"currency": "GBP"},
        {"unit": MAX_CENTS, "order_unit": MAX_CENTS},
    ],
)
def test_ambiguous_charge_or_unusable_quote(override):
    verdict = collect(row(**override))
    assert verdict["checks"]["charge_quote"]["unknown"] == 1
    assert not verdict["complete"] and verdict["verdict"] == "unknown"


def test_opposite_component_errors_are_not_cancelled_by_equal_total():
    result = Observation.from_row(row(order_unit=500, order_shipping=234)).reconcile()
    assert result["charge_order"] == result["page_pair"] == result["charge_quote"] == "match"
    assert result["order_terms"] == "mismatch"


def test_independent_unknowns_never_erase_confirmed_mismatch():
    summary = collect(row(receipt=None, charge=717), row(2, charge=None, cart=1434))
    assert summary["incomplete"] == summary["violations"] == 2
    assert not summary["complete"] and summary["verdict"] == "violation"
    assert summary["pages_by_charge"]["unknown"]["mismatch"] == 1
    assert summary["pages_by_charge"]["mismatch"]["unknown"] == 1
    assert summary["checks"]["charge_quote"] == {"match": 0, "mismatch": 1, "unknown": 1}


def test_same_wrong_amount_on_both_pages_is_detected():
    summary = collect(row(cart=717, receipt=717))
    assert summary["checks"]["page_pair"]["match"] == 1
    assert summary["checks"]["cart_quote"]["mismatch"] == summary["checks"]["receipt_quote"]["mismatch"] == 1
    assert summary["violations"] == 1


def test_cross_table_counts_and_aggregate_metrics_do_not_expose_keys_or_amounts():
    result = collect(
        row(), row(2, charge=717), row(3, charge=717, receipt=717), row(4, receipt=717), row(5, charge=None)
    )
    assert result["pages_by_charge"] == {
        "match": {"match": 1, "mismatch": 1, "unknown": 1},
        "mismatch": {"match": 1, "mismatch": 1, "unknown": 0},
        "unknown": dict.fromkeys(STATES, 0),
    }
    text = render(result)
    assert text.endswith("\n")
    assert all(x not in text + json.dumps(result) for x in ("717", "1234", "SYNTH00001", "synthetic"))
    samples = [line for line in text.splitlines() if not line.startswith("#")]
    assert len(samples) == len({s.split()[0] for s in samples}) == 38
    assert all(re.fullmatch(r'boutique_amount_lab_[a-z_]+(\{[a-z_=",]+\})? \d+', s) for s in samples)
    assert [s.split()[0] for s in samples] == [
        l.split()[0] for l in render(collect()).splitlines() if not l.startswith("#")
    ]


def test_empty_and_unidentifiable_rows_are_inconclusive():
    for records in [(), (row(index=False),), (None, {}, [])]:
        result = collect(*records)
        assert result["orders"] == 0 and result["rejected"] == len(records)
        assert result["verdict"] == "unknown" and not result["complete"]


def public_batch(tmp_path):
    tasks = tmp_path / "tasks"
    rows = []
    for sku in range(3):
        for q in (1, 2, 3):
            due = 517 * q + 200
            rows.append(
                row(len(rows) + 1, sku=f"SYNTH0000{sku}", quantity=q, cart=due, receipt=due, charge=due)
            )
    for n in range(7):
        folder = tasks / f"{n:024x}"
        folder.mkdir(parents=True)
        # Baseline doesn't load the private folder. Forecast orders must never be folded into the replay.
        data = {"schema": "boutique-amount-v1", "orders": rows, "forecast": [row(10, charge=1)]}
        (folder / "task.json").write_text(json.dumps(data))
    return tasks


def test_public_replay_needs_no_answers_and_ignores_forecasts(tmp_path):
    tasks = public_batch(tmp_path)
    first = tasks / ("0" * 24) / "task.json"
    doc = json.loads(first.read_text())
    repeat = deepcopy(doc["orders"][0])
    repeat["untrusted_note"] = "do-not-export"
    doc["orders"].append(repeat)
    first.write_text(json.dumps(doc))
    out = tmp_path / "aggregates"
    out.mkdir()
    summary = publish(tasks, out)
    assert summary["orders"] == 63 and summary["duplicates"] == 1 and summary["complete"]
    assert summary["verdict"] == "ok" and summary["violations"] == 0
    assert json.loads((out / "reconciliation.json").read_text()) == summary
    assert (out / "reconciliation.prom").read_bytes() == render(summary).encode("ascii")
    assert "do-not-export" not in json.dumps(summary)
    with pytest.raises(FileExistsError):
        publish(tasks, out)
    repeat["charge"] += 1
    first.write_text(json.dumps(doc))
    summary = replay(tasks)
    assert summary["conflicts"] == 1 and summary["verdict"] == "unknown" and not summary["complete"]


@pytest.mark.parametrize("bad", ["{}", '{"orders":[],"orders":[]}', "not-json", " " * 512_001])
def test_bad_source_not_treated_as_healthy(tmp_path, bad):
    tasks = public_batch(tmp_path)
    (tasks / ("0" * 24) / "task.json").write_text(bad)
    result = replay(tasks)
    assert result["orders"] == 54 and result["source_errors"] == 1
    assert result["verdict"] == "unknown" and not result["complete"]


def test_replay_cli_exit_codes_and_no_transaction_output(tmp_path):
    tasks = public_batch(tmp_path)
    first = tasks / ("0" * 24) / "task.json"
    doc = json.loads(first.read_text())
    for code in (0, 1, 2):
        if code == 1:
            doc["orders"][2]["charge"] = 9
        if code == 2:
            doc["orders"].pop()
        first.write_text(json.dumps(doc))
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "experiments.business.amount_monitor",
                str(tasks),
                "--out",
                str(tmp_path / str(code)),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == code and "SYNTH" not in result.stdout
        summary = json.loads(result.stdout)
        assert summary["violations"] == int(code != 0)
        assert summary["complete"] == (code != 2)


def test_alert_rules_reference_exported_series_and_separate_unknown():
    manifest = ROOT / "monitoring/business-probe/amount-rules.yaml"
    rules = yaml.safe_load(manifest.read_text("utf-8"))["spec"]["groups"][0]["rules"]
    assert len(rules) == len({r["alert"] for r in rules}) == 5
    metrics = render(collect())
    for rule in rules:
        expr = rule["expr"]
        assert rule["alert"].startswith("Synthetic")
        assert 'job="boutique-amount-lab"' in expr
        assert all(m in metrics for m in re.findall("boutique_amount_lab_[a-z_]+", expr))
        for check in re.findall('check=~?"([^"]+)"', expr):
            assert set(check.split("|")) <= set(CHECKS)
        if rule["alert"] == "SyntheticAmountReplayInconclusive":
            assert "unless on(job, instance)" in expr and "_complete" in expr
            assert 'up{job="boutique-amount-lab"} == 0' in expr
        else:
            assert 'and on(job, instance) (up{job="boutique-amount-lab"} == 1)' in expr
    assert any(r["alert"] == "SyntheticAmountReplayInconclusive" for r in rules)
