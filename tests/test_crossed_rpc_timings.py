import pytest

from scripts import crossed_rpc_timings as r


def sample(index):
    scene = r.scene(index)
    origin = 100 * r.PERIOD
    first, last = origin - 500 * r.MS, origin + 25 * r.PERIOD
    logs = {
        k: [["clock", k, "time:[1111]", first], ["ready", k, first + 100 * r.MS]]
        for k in "ABXY"
    }
    for ident, edge, i, _ in r.ids(scene["count"]):
        a, x = edge
        start = origin + (i - 1) * r.PERIOD if i else first + 50 * r.MS
        request = start + r.MS + (i > 0 and scene["shaped"] == x) * scene["ms"] * r.MS
        inner = (
            request + 3000 + (i > 0 and scene["application"] == x) * scene["ms"] * r.MS
        )
        reply = inner + r.MS
        end = reply + r.MS + (i > 0 and scene["shaped"] == a) * scene["ms"] * r.MS
        logs[a].append(
            [
                "client",
                ident,
                start if i else 0,
                start,
                start + 500,
                end - 500,
                end,
                True,
            ]
        )
        logs[x].append(
            [
                "server",
                ident,
                request,
                request + 500,
                inner,
                reply - 1000,
                reply - 500,
                reply,
                True,
            ]
        )
    for k in "AB":
        logs[k].append(["done", k, last])
    return logs, scene["count"], origin


@pytest.mark.parametrize("i", range(11))
def test_schedule_and_segments(i):
    rows = r.read(*sample(i))
    assert len(rows) == 4 * (8 * r.scene(i)["count"] + 1)
    result = r.check(i, rows)
    assert result["eligible"] and result["common"]
    target = result["metrics"][result["target"]]
    assert (target["forward"][0] > 100 * r.MS) == (
        r.scene(i)["kind"] in ("receiver", "joint")
    )
    assert (target["back"][0] > 100 * r.MS) == (r.scene(i)["kind"] == "caller")
    assert (target["handler"][0] > 100 * r.MS) == (r.scene(i)["kind"] == "app")


@pytest.mark.parametrize("clock", ["unknown", "time:[1234]"])
def test_hide_unverified_direction(clock):
    logs, n, start = sample(0)
    logs["Y"][0][2] = clock
    result = r.check(0, r.read(logs, n, start))
    assert not result["common"] and result["metrics"]["AX"]["forward"] is None
    assert result["metrics"]["AX"]["back"] is None


@pytest.mark.parametrize(
    "error",
    [
        "miss",
        "duplicate",
        "cross",
        "negative",
        "failed",
        "late",
        "role",
        "due",
        "clock",
    ],
)
def test_incomplete_does_not_become_evidence(error):
    logs, n, start = sample(0)
    if error == "miss":
        logs["X"].pop()
    elif error == "duplicate":
        logs["A"].append(logs["A"][2])
    elif error == "cross":
        logs["A"][2][1] = "BX-00-01-1"
    elif error == "negative":
        logs["X"][2][2] = 0
    elif error == "failed":
        logs["X"][2][-1] = False
    elif error == "late":
        logs["B"][1][-1] = start + 1
    elif error == "role":
        logs["A"][0][1] = "X"
    elif error == "due":
        logs["B"][4][2] += 1
    else:
        logs["A"][0][2] = "invalid"
    with pytest.raises(ValueError):
        r.read(logs, n, start)


def test_out_of_range_and_arithmetic():
    rows = r.read(*sample(0))
    rows[1][3] = 101 * r.MS
    assert not r.check(0, rows)["eligible"]
    rows[1][8] += 1
    with pytest.raises(ValueError):
        r.check(0, rows)
