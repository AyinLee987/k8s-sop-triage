import json

import pytest

from scripts import cart_priority_trial as trial


def batches():
    return json.loads(trial.LEDGER.read_text(encoding="utf-8"))


def test_both_orders():
    result = trial.compare(batches())
    assert result["gaps"] == [[3, 0], [3, 0], [1, 1], [2, 1]]
    assert result["near"] == 4
    for method, n in [("absolute", 4), ("ratio", 6), ("segments", 10)]:
        assert result["totals"][method] == {
            "aligned": n,
            "opposite": 10 - n,
            "abstain": 0,
            "false_alarm": 0,
        }
    old = trial.previous()
    assert len(old) == 11
    assert all(x == y for x, y in old.values())
    assert sum(pair[0] is None for pair in old.values()) == 1


@pytest.mark.parametrize(
    ("delay1", "delay2", "chosen"),
    [
        (180000, 179999, "directory"),
        (179999, 180000, "basket"),
        (180000, 180000, None),
        (179999, 179999, None),
    ],
)
def test_endpoint_boundaries(delay1, delay2, chosen):
    votes = trial.choose(1000, 180, delay1, delay2)
    assert votes == {"absolute": "directory", "ratio": "directory", "segments": chosen}
    assert trial.choose(1000, 179, delay1, delay2)["absolute"] is None


def test_ground_truth_not_used_for_measurements():
    raw = batches()
    for r in raw[0]["rows"]:
        if r[0] == "M" and r[1]:
            r[-1][-2:] = [200000, 26]
    result = trial.compare(raw)
    assert result["totals"]["segments"]["opposite"] == 1
    assert result["totals"]["ratio"]["opposite"] == 4


@pytest.mark.parametrize(
    "issue", ["order", "grpc", "image", "missing", "wrong", "negative", "bool"]
)
def test_invalid_published_receipts(issue):
    raw = batches()
    if issue == "order":
        raw.reverse()
    if issue == "grpc":
        raw[1]["grpc"] = "0.1.0"
    if issue == "image":
        raw[0]["images"]["server"] = "changed"
    if issue == "missing":
        raw[1]["rows"].pop()
    if issue == "wrong":
        raw[1]["rows"][1][4].pop()
    if issue == "negative":
        raw[1]["rows"][2][4][-1] = -1
    if issue == "bool":
        raw[1]["rows"][3][2] = True
    with pytest.raises(ValueError):
        trial.compare(raw)


def receipt():
    rows, logs = [], []
    for index, (g, i) in enumerate(trial.schedule("forward")):
        calls = [[*s, 15] for s in trial.expected(g)]
        rows.append(
            json.dumps({"visit": str(index), "group": g, "index": i, "calls": calls})
        )
        for method, path, code in (
            ("GET", "/product/" + trial.worker.ITEM, 200),
            ("POST", "/cart", 302),
        ):
            row = {
                "session": str(index),
                "http.req.id": str(index) + method,
                "http.req.method": method,
                "http.req.path": path,
                "message": "request started",
            }
            logs.append(json.dumps(row))
            row.update(
                {
                    "message": "request complete",
                    "http.resp.status": code,
                    "http.resp.took_ms": 5,
                }
            )
            logs.append(json.dumps(row))
    rows.append(json.dumps({"grpc": "1.59.2", "completed": "forward"}))
    return {"images": {}, "order": "forward", "reader": rows, "server": logs}


@pytest.mark.parametrize(
    "bad",
    ["retry", "product", "empty", "visit", "status", "missing", "repeated", "reversed"],
)
def test_operator_join(bad):
    raw = receipt()
    assert len(trial.import_batch(raw)["rows"]) == 24
    rows, logs = raw["reader"], raw["server"]
    v = json.loads(rows[-2])
    if bad == "retry":
        v["calls"].append(v["calls"][0])
    if bad == "product":
        v["calls"][0][2] = 1
    if bad == "empty":
        v["calls"][4][2] = 5
    if bad == "visit":
        v["visit"] = "0"
    if bad == "status":
        logs[-1] = logs[-1].replace("302", "200")
    if bad == "missing":
        logs.pop()
    if bad == "repeated":
        logs.append(logs[0])
    if bad == "reversed":
        logs[0], logs[1] = logs[1], logs[0]
    rows[-2] = json.dumps(v)
    with pytest.raises((ValueError, KeyError)):
        trial.import_batch(raw)
