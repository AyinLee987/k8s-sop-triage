import copy

import pytest

from scripts import restart_owner_trial as trial


def table(aux):
    named, first, native, unnamed = (
        ["NAME DECLARED STATUS RESTARTS"],
        ["NAME FIRST RESTARTS"],
        ["NAME READY STATUS RESTARTS AGE"],
        ["NAME DECLARED RESTARTS"],
    )
    pods = {}
    names = ["server", aux]
    expected = [(), ("server",), (aux,), tuple(names)]
    if aux == "telemetry":
        expected.reverse()
    for pod, group in zip(trial.PODS, expected, strict=True):
        st = sorted(names)
        states = [
            [
                n,
                int(n in group),
                17 if n in group else None,
                "exit" if n in group else "missing",
            ]
            for n in st
        ]
        nums = ",".join(str(x[1]) for x in states)
        named.append(f"{pod} server,{aux} {','.join(st)} {nums}")
        first.append(f"{pod} server {nums[0]}")
        native.append(f"{pod} 2/2 Running {len(group)} (12s ago) 21s")
        unnamed.append(f"{pod} server,{aux} {nums}")
        pods[pod] = {"stable": True, "states": states}
    return {
        "aux": aux,
        "image": "fake",
        "pods": pods,
        "tables": dict(
            zip(
                trial.COLUMNS,
                ["\n".join(x) for x in (first, native, named, unnamed)],
                strict=True,
            )
        ),
    }


def test_per_counter_limits():
    s = trial.summarize([table(aux) for aux in trial.HELPERS])
    assert s["totals"]["fixture"] == 8
    assert s["totals"]["all_miss"] == 2
    assert s["totals"]["server_excess"] == s["totals"]["server_miss"] == 1
    assert s["totals"]["positive_exit"] == s["totals"]["zero_missing"] == 8
    a, b, c, d = s["views"].values()
    assert a["any_correct"] == 4 and not a["server_correct"]
    assert b["any_correct"] == 8 and b["server_correct"] == 2
    assert c["owners_correct"] == 8 and d["owners_correct"] == 4


def test_bad_label_and_incomplete_owner():
    batches = [table(aux) for aux in trial.HELPERS]
    batches[0]["pods"]["sample-1"]["stable"] = False
    batches[1]["pods"]["sample-4"]["states"][0][1] = 3
    batches[0]["tables"]["named"] = batches[0]["tables"]["named"].replace(
        "sample-2", "sample-1"
    )
    s = trial.summarize(batches)
    assert s["totals"]["fixture"] == 6
    assert s["views"]["named"]["owners_correct"] == 3
    assert s["views"]["native"]["any_unknown"] == 2


@pytest.mark.parametrize("row", ["1 (4m36s ago) 8m", "1 9m"])
def test_native_row(row):
    raw = "NAME READY STATUS RESTARTS AGE\nsample-1  2/2    Running   " + row
    assert trial.cells("native", raw)["sample-1"] == ["1"]


@pytest.mark.parametrize("row", ["1 (2s ago) 3s abc", "", "0 (x y) 10s", "0 (3s ago)"])
def test_unknown_native(row):
    raw = "NAME READY STATUS RESTARTS AGE\nsample-1  2/2    Running   " + row
    assert not trial.cells("native", raw)["sample-1"]


def test_resource_version_and_unavailable_previous():
    names = ("server", "helper")
    doc = {
        "metadata": {"uid": "1", "resourceVersion": "2"},
        "spec": {"containers": [{"name": k} for k in names]},
        "status": {
            "phase": "Running",
            "containerStatuses": [
                {
                    "name": k,
                    "ready": True,
                    "state": {"running": {}},
                    "lastState": {"terminated": {"exitCode": 17}},
                    "restartCount": 1,
                }
                for k in names
            ],
        },
    }
    logs = {k: [["received", "RUN " + k], ["failure", ""]] for k in names}
    other = copy.deepcopy(doc)
    other["metadata"]["resourceVersion"] = "3"
    x = trial.evidence(doc, other, logs, "helper")
    assert not x["stable"] and x["states"][0] == ["server", 1, 17, "failure"]
    logs["server"][0][1] = "RUN helper"
    with pytest.raises(ValueError):
        trial.evidence(doc, doc, logs, "helper")


def test_public_restart_counts_and_tables():
    result = trial.summarize(trial.load(trial.LEDGER))
    totals = result["totals"]
    assert totals["fixture"] == totals["positive_exit"] == totals["zero_missing"] == 8
    assert totals["reversed"] == 4
    assert totals["server_excess"] == totals["server_miss"] == 1
    for label, expected in zip(trial.COLUMNS, (0, 2, 8, 4), strict=True):
        c = result["views"][label]
        assert c["owners_correct"] == c["server_correct"] == expected
        assert not c["owners_wrong"] and not c["server_wrong"] and not c["any_wrong"]
