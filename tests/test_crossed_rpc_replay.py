import pytest

from scripts import crossed_rpc_replay as r


def case(index):
    rpc = r.rpc
    plan = rpc.scene(index)
    cpu = {}
    for role in "ABXY":
        limits = (
            {"client": 1000}
            if role in "AB"
            else {"server": 20 if role == plan["limited"] else 200, "relay": 1000}
        )
        limits["parent"] = sum(limits.values())
        cpu[role] = {
            name: [100 * limit, 100000, 5 if limit == 20 else 0, 100, 150000, 33000]
            for name, limit in limits.items()
        }
    row = {
        "index": index,
        "queue": {"packets": 50, "drops": 0} if plan["shaped"] else None,
        "cpu": cpu,
        "health": {k: {p: [1, 0, 0] for p in r.TYPES} for k in "XY"},
        "events": {k: {} for k in "ABXY"},
        "logs": {k: {"lines": 1, "error_lines": 0} for k in "XY"},
        "rows": [],
    }
    for _, edge, batch, slot in rpc.ids(plan["count"]):
        wait = plan["ms"] * rpc.MS
        fwd = rpc.MS + wait * (plan["shaped"] == edge[1])
        back = rpc.MS + wait * (plan["shaped"] == edge[0])
        pause = wait * (plan["application"] == edge[1])
        inner = rpc.MS + 25 * rpc.MS * (plan["limited"] == edge[1])
        process = pause + inner
        row["rows"].append(
            [
                edge,
                batch,
                slot,
                0,
                process + fwd + back,
                process,
                inner,
                0,
                fwd,
                0,
                pause,
                0,
                0,
                back,
                0,
            ]
        )
    return row


def test_two_paths_and_weak_quota_signal():
    cells = [case(i) for i in range(1, 11)]
    checks = r.summarize(cells)
    assert checks["release"] and all(v["covered"] for v in checks["effects"].values())
    cells[8]["cpu"]["X"]["server"][2] = 4
    checks = r.summarize(cells)
    assert checks["release"] and not checks["effects"]["currency"]["covered"]
    cells[2]["queue"]["drops"] = 1
    assert not r.summarize(cells)["release"]


@pytest.mark.parametrize(
    "error", ["counter", "shape", "parent", "probe", "missing", "leak", "log"]
)
def test_reject_bad_snapshots(error):
    row = case(3)
    if error == "counter":
        row["cpu"]["X"]["relay"][2] = 101
    elif error == "shape":
        row["queue"]["drops"] = -1
    elif error == "parent":
        row["cpu"]["Y"]["parent"][0] = 102000
    elif error == "probe":
        row["health"]["X"]["Liveness"] = [1, True, 0]
    elif error == "missing":
        row["rows"].pop()
    elif error == "leak":
        row["events"]["Y"]["private"] = 1
    else:
        row["logs"]["X"]["error_lines"] = 2
    with pytest.raises(ValueError):
        r.audit(row)


def test_counter_decrease():
    assert r.delta([1, 0, 0], [2, 3, 0], 3) == [1, 3, 0]
    with pytest.raises(ValueError):
        r.delta([10, 1, 1], [9, 1, 1], 3)


def test_missing_probe_interval_is_not_success():
    row = case(1)
    row["health"]["X"]["Liveness"] = [0] * 3
    result = r.audit(row)
    assert not result["eligible"] and not result["probes_sampled"]


def test_exact_five_percentage_points():
    src = case(7)
    src["cpu"]["X"]["server"][2] = 10
    dst = case(9)
    dst["cpu"]["X"]["server"][2] = 15
    result = r.combination([src, dst], [r.audit(src), r.audit(dst)], "currency")
    assert result["covered"] and result["throttle_increase"] == 0.05


def test_entire_measurement_and_both_clients_are_observed():
    records = {k: [["client", k, 0, 0, 0, 0, 14, True], ["done", k, 15]] for k in "AB"}
    r.verify_span(records, True, 15)
    r.verify_span(records, False, 14)
    with pytest.raises(ValueError):
        r.verify_span(records, True, 14)
    records["B"][0][-2] = 16
    with pytest.raises(ValueError):
        r.verify_span(records, False, 17)
