"""Offline integrity tests. Real HTTP/gRPC transactions are exercised by the amount CLI."""

from copy import deepcopy
import json

import pytest

from experiments.business import amount as a
from experiments.business.amount_score import grade_one, score
from triage.business_probe import ProbeResult


def _observations(case):
    rows = []
    for sku, q in a.VISIBLE + a.FORECAST:
        unit, fee = a.PRICES[sku]
        total = unit * q + fee
        cart, receipt, charge = (total + d for d in a.signature(case, sku, q))
        rows.append(
            {
                "sku": sku,
                "quantity": q,
                "unit": unit,
                "shipping": fee,
                "cart": cart,
                "receipt": receipt,
                "charge": charge,
                "order_unit": unit // 100 * 100 if case == "M05" and q > 1 else unit,
                "order_shipping": fee,
            }
        )
    return rows


def _sample(case):
    task, expectations = a.split(_observations(case))
    obj, mechanism = a.CASES[case]
    reply = {"object": obj, "mechanism": mechanism, **expectations}
    return task, {"case": case, **deepcopy(reply)}, reply


@pytest.mark.parametrize("case", a.CASES)
def test_held_out_order_amounts_stay_private(case):
    task, truth, reply = _sample(case)
    assert len(task["orders"]) == 9 and len(task["forecast"]) == 2
    assert all(set(o) == {"order", "sku", "quantity", "unit", "shipping"} for o in task["forecast"])
    assert case not in json.dumps(task)
    reply["effects"].reverse()
    assert grade_one(task, truth, reply)["joint"]
    reply["forecast"][0][3] += 1
    graded = grade_one(task, truth, reply)
    assert graded["effects"] and graded["mechanism"] and not graded["forecast"] and not graded["joint"]


def test_per_unit_and_doubled_freight_require_a_third_quantity():
    sku = "1YMWWN1N4O"
    for case in a.CASES:
        assert a.signature(case, sku, 1) == [0, 0, 0]
    assert a.signature("M04", sku, 2) == a.signature("M02", sku, 2) == [0, 0, 350]
    assert a.signature("M04", sku, 3) == [0, 0, 700]
    assert a.signature("M02", sku, 3) == [0, 0, 350]
    assert a.signature("M01", sku, 3) == [0, 0, -1458]
    assert a.signature("M03", sku, 3) == [0, -1458, 0]
    assert a.signature("M05", sku, 3) == [0, -87, -87]
    assert a.signature("M05", "66VCHS5JN2", 3) == [0, 0, 0]
    assert a.signature("M06", sku, 3) == [700, 0, 0]


def test_charge_can_be_wrong_while_both_pages_agree():
    sku = "OLJCESPC7Z"
    checks = dict.fromkeys(("display_total", "cart_contents", "cart_cleared"), "pass")
    result = ProbeResult("ok", "done", checks, "", 200, 0.1, 1234, 1234)
    assert "cart_cents" not in result.as_dict() and "receipt_cents" not in result.as_dict()

    def price(kind, units, nanos=0):
        return {"kind": kind, "currency": "USD", "units": units, "nanos": nanos}

    def cart(n):
        return {"method": "cartservice.GetCart", "session": 4, "lines": n, "status": "OK"}

    records = [
        cart(0),
        price("catalog", 5, 170000000),
        {"method": "cartservice.AddItem", "session": 4, "status": "OK"},
        cart(1),
        price("shipping", 2),
        price("catalog", 5, 170000000),
        cart(1),
        price("catalog", 5, 170000000),
        price("shipping", 2),
        price("charge", 7, 170000000),
        {"method": "paymentservice.Charge", "status": "OK"},
        {"method": "cartservice.EmptyCart", "session": 4, "status": "OK"},
        price("order_unit", 5, 170000000),
        {"kind": "order_quantity", "quantity": 2},
        price("order_shipping", 2),
        {"method": "emailservice.SendOrderConfirmation", "status": "OK"},
        cart(0),
    ]
    row = a.verify_order("M01", sku, 2, result, records)
    assert row["cart"] == row["receipt"] == 1234 and row["charge"] == 717
    with pytest.raises(RuntimeError, match="not observed"):
        a.verify_order("M00", sku, 2, result, records)
    with pytest.raises(RuntimeError, match="quote"):
        a.verify_order("M01", sku, 2, result, records + [price("charge", 7, 170000000)])
    with pytest.raises(RuntimeError, match="quote"):
        a.verify_order("M01", sku, 2, result, [e for e in records if e.get("kind") != "charge"])
    with pytest.raises(RuntimeError, match="transaction"):
        a.verify_order("M01", sku, 2, result, records[:-1])


@pytest.mark.parametrize(
    "patch",
    [
        {"currency": "EUR"},
        {"units": -1},
        {"nanos": 1},
        {"units": True},
        {"nanos": 1_000_000_000},
        {"units": 1.0},
    ],
)
def test_cents_rejects_ambiguous_values(patch):
    with pytest.raises(ValueError):
        a.cents({"currency": "USD", "units": 5, "nanos": 0, **patch})


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"forecast": [[True, 0, 0, 0]]},
        {"forecast": [[10, 0.0, 0, 0]]},
        {"forecast": [[1, 0, 0, 0]]},
        {"effects": [[2, 0, 0, 0]] * 2},
    ],
)
def test_invalid_predictions(bad):
    task, truth, reply = _sample("M02")
    assert not grade_one(task, truth, {**reply, **bad} if bad else bad)["valid"]


def test_amount_key_and_observation_drift_are_not_agent_errors():
    task, truth, reply = _sample("M05")
    task["orders"][0]["order_unit"] += 1
    with pytest.raises(ValueError):
        grade_one(task, truth, reply)
    task, truth, reply = _sample("M05")
    truth["forecast"][0][2] += 1
    with pytest.raises(ValueError):
        grade_one(task, truth, reply)
    assert not grade_one(*_sample("M02")[:2], _sample("M04")[2])["joint"]


def test_partial_batch_keeps_full_denominator(tmp_path):
    out = tmp_path / "batch"
    replies = tmp_path / "agent"
    replies.mkdir()
    a.export({case: _observations(case) for case in a.CASES}, out)
    assert json.loads((out / "private" / "visibility.json").read_text()) == {
        "orders": 63,
        "charge_mismatch": 22,
        "charge_mismatch_with_agreeing_pages": 18,
        "page_disagreement_with_correct_charge": 12,
    }
    answers = json.loads((out / "private" / "answers.json").read_text())["answers"]
    for key, truth in answers.items():
        file = replies / f"{key}.json"
        if truth["case"] == "M02":
            file.write_text("missing JSON")
        elif truth["case"] != "M04":
            file.write_text(json.dumps(_sample(truth["case"])[2]))
    summary = score(out, replies)
    assert (summary["total"], summary["missing"], summary["valid"], summary["joint"]) == (7, 1, 5, 5)


def test_abort_disarms_control_and_no_explicit_checkout_retries(tmp_path, monkeypatch):
    flag, log = tmp_path / "control", tmp_path / "rpc"
    log.touch()
    starts = []

    def fail(url, **kwargs):
        assert kwargs["sandbox"] is True
        if flag.exists():
            starts.append(1)
            raise TimeoutError

    monkeypatch.setattr(a, "run_once", fail)
    monkeypatch.setattr(a, "verify_order", lambda *args: {})
    with pytest.raises(TimeoutError):
        a.exercise("fixture", flag, log)
    assert not flag.exists() and starts == [1]
