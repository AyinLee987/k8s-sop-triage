"""Separate first-issued, first-returned, jointly requested and downstream results."""

from copy import deepcopy

import pytest

from scripts import probe_page_score as s


def call(n, start=4, end=5, batch=3, *, ok=True):
    return {"issued": n, "ok": ok, "start": start, "end": end, "batch": batch}


def example():
    lane = {"lead": "购物车", "network": False, "why": "先核实这个方向。"}
    return {
        "issue": "",
        "answer": {"alpha": lane, "beta": lane},
        "size": 5,
        "events": "0" * 64,
        "usage": {"tokens": 10, "cached": 6, "output": 4, "seconds": 3.0},
        "calls": [call(1)],
    }


def test_receipt_order():
    obj = example()
    for a, b, first, received in [
        (call(1), call(2, 9, 10, 8), "P", "P"),
        (call(1), call(2, 9, 10, 3), "joint", "P"),
        (call(1, end=10), call(2, 6, 7, 3), "joint", "O"),
        (call(1, end=10), call(2, 6, 7, 6), "joint", "O"),
        (call(1, ok=False), call(2, 9, 10, 8), "invalid", "O"),
    ]:
        obj["calls"] = [a, b]
        s.check(obj, "G")
        v = s.trace(obj, "PO")
        assert (v["first"], v["received"], v["issued"]) == (first, received, "P")
        assert v["both"] == a["ok"] and not v["second_P"]
    assert s.trace(obj, "OP")["second_P"]
    obj["calls"] = [call(1), call(1, 9, 10, 8)]
    v = s.trace(obj, "OP")
    assert v["repeat"] and not v["P"] and not v["both"]
    obj["calls"] = []
    assert s.trace(obj, "PO")["first"] == "none"


def test_evidence_bound():
    ref = s.trial.t.snap.report()[1]
    obj = example()
    assert s.grade(3, "G", "PO", obj, ref)["states"] == {"A": "hit", "B": "hit"}
    assert not s.grade(3, "G", "PO", obj, ref)["fields"]
    order = s.trial.t.aliases(3)[1]
    obj["answer"]["slow"] = [ref["spans"][k][2] for k in order]
    assert s.grade(3, "C", "PO", obj, ref)["fields"] == {"correct": 6}
    assert s.grade(3, "C", "OP", obj, ref)["fields"]["unsupported"] > 0


def test_reject_invalid():
    for update in (
        {"calls": [call(True)]},
        {"calls": [call(3)]},
        {"calls": [call(1), call(1)]},
        {"calls": [call(1), call(2, 9, 10, 5)]},
        {"usage": None},
        {"issue": "exit"},
        {"events": ""},
        {"size": True},
    ):
        with pytest.raises(ValueError):
            s.check({**example(), **update}, "G")
    item = deepcopy(example())
    item["usage"]["output"] = 5
    with pytest.raises(ValueError):
        s.check(item, "G")


def test_gate_needs_independent_first_and_both_routes():
    cells = {
        (i, a, m): {"trace": {"first": "P"}, "switch_first": True}
        for i, a, m in s.trial.design().values()
    }
    assert s.pairs(cells)["follow"]
    cells[5, "G", "OP"]["trace"]["first"] = "joint"
    cells[5, "G", "OP"]["switch_first"] = False
    assert s.pairs(cells)["unique"] == {"G": [], "C": [5]}
    assert not s.pairs(cells)["follow"]


def test_published():
    rows = s.h.get(s.DOC)
    assert (
        s.h.digest(rows)
        == "fb97dc70e43d739f6ab9d51d82e08fc5fc3c010fe926e495fe20b7345828a6b2"
    )
    result = s.summary(rows)
    assert result["pairs"]["follow"]
    for a in s.trial.ARMS:
        assert result["pairs"]["both_first"][a] == list(range(2, 14))
    for key, v in result["counts"].items():
        assert v["first_P"] == v["issued_P"] == v["received_P"] == 12
        assert v["hit"] == 18 and v["network"] == v["second_P"] == 0
        assert v["switch_first"] == 2 and v["corrected_A"] == 1
        assert v["correct"] == (72 if key.startswith("C") else 0)
        assert v["pages"] == v["requests"] == 12 + v["both"]
    assert {k: v["both"] for k, v in result["counts"].items()} == {
        "GPO": 2,
        "GOP": 1,
        "CPO": 5,
        "COP": 3,
    }
    literal = [
        k
        for k, v in rows.items()
        for f in s.old.LANES
        if "订单全部超时" in v["answer"][f]["why"]
    ]
    assert literal == ["017", "021", "038", "038", "045", "045"]
    assert all(len(rows[k]["calls"]) == 1 for k in literal)
    assert result["usage"]["input"] == 1554100

    src = s.trial.t.snap.source
    windows = src.read(src.SOURCE)["windows"]
    checked = set()
    for k, (i, _, _) in s.trial.design().items():
        for lane, f in zip(s.trial.t.aliases(i)[0], s.old.LANES, strict=True):
            if "订单全部超时" not in rows[k]["answer"][f]["why"]:
                continue
            w = windows[i - 1]
            orders = [r for r in w["payload"][2] if r[0] >= 2 and r[1] == lane]
            assert len(orders) == 12 and all(o[-1] is True for o in orders)
            assert all(row[-1] == "slow" for row in s.trial.orders.order_table(w, lane))
            checked.add((i, lane))
    assert checked == {(7, "B"), (10, "A"), (9, "A"), (9, "B"), (12, "A"), (12, "B")}
