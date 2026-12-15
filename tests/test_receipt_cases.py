"""Synthetic --receipts records only. No sandbox, previous attempts or private source data."""

import json
import random
import re
from copy import deepcopy

import pytest

from experiments.business.receipt_cases import compose, compose_one


@pytest.fixture
def capture():
    return sample_capture()


def sample_capture():
    def get(n):
        return {"method": "cartservice.GetCart", "status": "OK", "lines": n}

    def call(method):
        return {"method": method, "status": "OK"}

    path = [
        get(0),
        call("cartservice.AddItem"),
        get(1),
        get(1),
        call("shippingservice.GetQuote"),
        call("paymentservice.Charge"),
        call("shippingservice.ShipOrder"),
        call("cartservice.EmptyCart"),
        call("emailservice.SendOrderConfirmation"),
        call("currencyservice.GetSupportedCurrencies"),
    ]
    cases = {}
    for name, count, after, received, posted in (
        ("P00", 10, 0, True, True),
        ("P01", 5, 1, False, False),
        ("P02", 7, 1, True, True),
        ("P03", 10, 0, True, True),
        ("R01", 6, 1, True, False),
        ("R02", 6, 1, True, True),
    ):
        calls = deepcopy(path[:count])
        messages = ["request started", "placing order"]
        if name in ("P00", "P03"):
            messages.append("order placed")
        if name != "P00":
            calls[-1]["status"] = "Unavailable"
            messages.append("request error")
        cases[name] = {
            "http_status": 200 if name == "P00" else 500,
            "frontend": messages + ["request complete"],
            "cart_lines_after": after,
            "rpc": calls + [get(after)],
            "receipts": (["received"] if received else []) + (["posted"] if posted else []),
        }
    return {"cases": cases, "orders": 16, "recoveries": 5, "expired_controls": 5}


def test_full_design_and_public_projection(capture):
    saved = deepcopy(capture)
    tasks, pages, keys = compose(capture, 41)
    names = [f"T{i:02d}" for i in range(1, 13)]
    assert list(tasks) == list(pages) == list(keys) == names
    assert compose(capture, 41) == (tasks, pages, keys)
    assert capture == saved
    assert compose(capture, 42)[2] != keys
    assert {(v["case"], v["mode"]) for v in keys.values()} == {
        ("P01", "full"),
        ("P02", "full"),
        ("P03", "full"),
        ("R01", "full"),
        ("R02", "full"),
        ("R01", "prefix"),
        ("R02", "prefix"),
        ("R01", "hidden"),
        ("R02", "hidden"),
        ("R02", "positive"),
        ("P02", "positive"),
        ("P03", "positive"),
    }
    slots = set()
    for name in names:
        task, page, key = tasks[name], pages[name], keys[name]
        assert set(key) == {"case", "mode", "slot", "failure", "posted", "actual"}
        case, mode, target = key["case"], key["mode"], key["slot"]
        raw = capture["cases"][case]
        assert task == {k: raw[k] for k in ("http_status", "frontend", "cart_lines_after")}
        assert task["http_status"] == 500
        assert set(page) == {"rpc", "journal", "coverage"}
        pairs = [[r["method"], r["status"]] for r in raw["rpc"]]
        assert page["rpc"] == {"slot": target, "calls": pairs}
        assert [m for m, s in pairs if s == "Unavailable"] == [key["failure"]]
        assert all(set(x) == {"slot", "events"} for x in page["journal"])
        observed = {r["slot"]: r["events"] for r in page["journal"]}
        assert len(observed) == len(page["journal"]) == 3
        assert observed.keys() == page["coverage"].keys()
        assert not slots.intersection(observed)
        assert all(re.fullmatch("[0-9a-f]{6}", slot) for slot in observed)
        slots.update(observed)
        assert (
            observed[target]
            == {"full": raw["receipts"], "prefix": ["received"], "hidden": [], "positive": ["posted"]}[mode]
        )
        assert page["coverage"][target] == ("complete" if mode == "full" else "sampled")
        assert key["actual"] is (case in ("P02", "P03", "R02"))
        assert key["posted"] is (None if mode in ("prefix", "hidden") else key["actual"])
    assert len(slots) == 36
    assert not re.search(
        r'"(P0[0-3]|R0[12]|case|actual|mode|failure|full|prefix|hidden|positive)"', json.dumps([tasks, pages])
    )
    # Mutating an output must not alter the source or a fresh projection.
    pages["T01"]["rpc"]["calls"][0].clear()
    tasks["T01"]["frontend"].clear()
    assert capture == saved and compose(capture, 41)[0]["T01"]["frontend"]


@pytest.mark.parametrize("mode", ["prefix", "hidden"])
def test_distinct_outcomes_indistinguishable_under_partial_capture(capture, mode):
    for seed in range(32):
        a = compose_one(capture, "R01", mode, random.Random(seed))
        b = compose_one(capture, "R02", mode, random.Random(seed))
        assert json.dumps(a[:2]) == json.dumps(b[:2])  # includes key order, windows and decoys
        assert a[2]["posted"] is b[2]["posted"] is None
        assert a[2]["actual"] is False and b[2]["actual"] is True


def test_noise_and_positions_do_not_track_target_or_sampling(capture):
    positions, coverage_positions, noise = set(), set(), set()
    designs = [(v["case"], v["mode"]) for v in compose(capture, 0)[2].values()]
    for seed in range(32):
        snapshots = set()
        for case, mode in designs:
            _, page, key = compose_one(capture, case, mode, random.Random(seed))
            target = key["slot"]
            journal = [(r["slot"], r["events"] if r["slot"] != target else None) for r in page["journal"]]
            coverage = [(s, v if s != target else None) for s, v in page["coverage"].items()]
            snapshots.add(json.dumps([target, journal, coverage]))
            positions.add([s for s, _ in journal].index(target))
            coverage_positions.add([s for s, _ in coverage].index(target))
            noise.add(tuple(v for s, v in coverage if s != target))
        assert len(snapshots) == 1
    assert positions == coverage_positions == {0, 1, 2}
    assert noise == {(a, b) for a in ("complete", "sampled") for b in ("complete", "sampled")}


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda cap: cap.update(orders=16.0),
        lambda cap: cap.update(recoveries=4),
        lambda cap: cap.update(expired_controls=True),
        lambda cap: cap.update(private="never-echo"),
        lambda cap: cap["cases"].pop("P00"),
        lambda cap: cap["cases"].update(unknown={}),
        lambda cap: cap["cases"]["P00"].update(cart_lines_after=False),
        lambda cap: cap["cases"]["P02"].update(http_status=200),
        lambda cap: cap["cases"]["P01"].update(error="never-echo"),
        lambda cap: cap["cases"]["P03"]["frontend"].remove("order placed"),
        lambda cap: cap["cases"]["R02"]["frontend"].append("never-echo"),
        lambda cap: cap["cases"]["P02"]["rpc"][0].update(lines=0.0),
        lambda cap: cap["cases"]["R01"]["rpc"][2].update(session="never-echo"),
        lambda cap: cap["cases"]["R01"]["rpc"][5].update(status="OK"),
        lambda cap: cap["cases"]["R02"]["rpc"][5].update(method="never-echo"),
        lambda cap: cap["cases"]["P03"]["rpc"].pop(5),
        lambda cap: cap["cases"]["R02"]["receipts"].reverse(),
        lambda cap: cap["cases"]["R01"]["receipts"].append("posted"),
        lambda cap: cap["cases"]["P02"]["receipts"].append("posted"),
        lambda cap: cap["cases"]["P01"].update(receipts=()),
    ],
)
def test_tampered_or_incomplete_captures_are_rejected_before_masking(capture, corrupt):
    corrupt(capture)
    with pytest.raises(ValueError, match="^incomplete or inconsistent receipt capture$"):
        compose(capture, 0)
    with pytest.raises(ValueError, match="^incomplete or inconsistent receipt capture$"):
        compose_one(capture, "R02", "hidden", random.Random(0))


def test_rejects_invalid_protocol(capture):
    for case, mode in (("P00", "full"), ("R01", "positive"), ("P02", "hidden"), ("R02", "unknown")):
        with pytest.raises(ValueError):
            compose_one(capture, case, mode, random.Random(1))
    for seed in (None, True, 1.0, "1"):
        with pytest.raises(ValueError):
            compose(capture, seed)
