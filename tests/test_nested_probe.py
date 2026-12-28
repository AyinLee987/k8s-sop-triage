"""R56 controls, recorded spans, and abstentions."""

import copy
from itertools import product

import pytest

from experiments.business import nested_probe_pod as manifest
from scripts import nested_probe as r


def test_controls():
    control = r.read()["contrast"]
    assert r.preliminary(control) == [
        (244.212, 241.885, 241.614),
        (243.573, 241.496, 1.039),
    ]


@pytest.mark.parametrize("stage", ["contrast", "batch"])
def test_pod_stays_isolated(stage):
    ns = "sop-trace-0123456789ab"
    base, old = manifest.base.render(ns)
    own, new = manifest.render(ns, stage)
    assert own == base
    for item, previous in zip(
        new["spec"]["containers"], old["spec"]["containers"], strict=True
    ):
        command = item.pop("command")
        assert command[:4] == ["python", "-B", "-u", "-c"]
        compile(command[-1], stage, "exec")
        previous.pop("command", None)
    assert old == new


def test_plan():
    plan = r.schedule("batch")
    assert len(plan) == 34
    assert plan[:2] == ((0, 0, 0),) * 2
    for k in range(2, 34, 8):
        block = plan[k : k + 8]
        assert {tuple(map(bool, p)) for p in block} == set(
            product((False, True), repeat=3)
        )
        assert all(sum(p) == 240 if any(p) else sum(p) == 0 for p in block)
    with pytest.raises(ValueError):
        r.schedule("repeat")


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "twice",
        "parent",
        "before",
        "after",
        "duration",
        "drift",
        "span",
        "short",
        "unmeasured",
        "replaced",
    ],
)
def test_invalid_control_stops(problem):
    b = r.read()["contrast"]
    row = b["data"][-1]
    server, client = sorted(row["spans"], key=lambda x: x["kind"])
    marker = row["marks"][0]
    if problem == "missing":
        row.pop("marks")
    elif problem == "twice":
        row["marks"].append(copy.copy(marker))
    elif problem == "parent":
        marker["id"] = client["id"]
    elif problem == "before":
        marker["start"] = client["end"] - 1
    elif problem == "after":
        marker["end"] = server["end"] + 1
    elif problem == "duration":
        marker["sleep"] = -1
    elif problem == "drift":
        marker["sleep"] -= 2 * r.NS
    elif problem == "span":
        client["ok"] = False
    elif problem == "short":
        row["elapsed"] = 1
    elif problem == "unmeasured":
        row["catalog"] = []
    elif problem == "replaced":
        b["image"] = "test"
    with pytest.raises(ValueError):
        r.preliminary(b)


def test_bad_zero_wait():
    b = r.read()["contrast"]
    b["data"][1]["elapsed"] = 31 * r.NS
    with pytest.raises(ValueError):
        r.preliminary(b)


def test_unknown_keeps_denominator():
    b = r.read()["batch"]
    b["data"][2]["spans"] = []
    items = r.replay(b, "batch")
    assert items[0][1] is None
    result = r.assess(items)
    assert result["planned"] == 32
    for row in result["scores"].values():
        for label in ("all", "directory"):
            assert row[label + "_unknown"] >= 1
            assert (
                sum(row[label + "_" + key] for key in ("matched", "wrong", "unknown"))
                == 32
            )


def test_published_capture():
    b = r.read()
    assert b["batch"]["result"] == {
        "result": "complete",
        "rows": 34,
        "batches": 4,
        "foreign": 0,
    }
    result = r.analyze(b)
    assert result["valid"] == result["planned"] == 32
    scores = result["scores"]
    assert [
        scores[k]["all_matched"] for k in ("total", "server", "client", "both", "proxy")
    ] == [4, 8, 8, 32, 16]
    assert scores["client"]["directory_matched"] == 32
    assert scores["proxy"]["directory_wrong"] == scores["proxy"]["false_positive"] == 8
    assert scores["proxy"]["all_wrong"] == 16
