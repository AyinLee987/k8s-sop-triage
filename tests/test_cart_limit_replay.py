import pytest

from scripts import cart_limit_replay as r

MS = 1_000_000


def example(i):
    arm = r.c.ORDER[i - 1]
    limit = "30m" if arm == "A" else "300m"
    elapsed = (325 if arm == "A" else 300) * MS

    def observation(t):
        t += 200 * i
        cpu = [r.c.QUOTA[limit], 100000, t, 5 * t, t * 2, t * 7]
        return {
            "start": t * r.NS,
            "stop": t * r.NS + MS,
            "leaf": cpu,
            "parent": cpu.copy(),
            "health": {k: [t, 0, 0] for k in r.c.TYPES},
            "queue": {"packets": 20 * t, "drops": 0},
        }

    return {
        "arm": arm,
        "stage": i,
        "limit": limit,
        "duration_ns": r.SCHEDULE + elapsed,
        "wall_reversals": 1,
        "background": [
            {
                "start": 8 * r.NS,
                "end": 9 * r.NS,
                "seen": 2,
                "totals": [[4, 0], [10, 0]],
            },
            {
                "start": 99 * r.NS,
                "end": 100 * r.NS,
                "seen": 28,
                "totals": [[74, 0], [110, 0]],
            },
        ],
        "readings": [observation(t) for t in (0, 45, 170)],
        "natural": {
            "total": 12,
            "GET": [[200, 300], [503, 426]],
            "POST": [[302, 1]],
            "slow": 2,
            "products": 2,
            "failed": 1,
        },
        "rows": [
            {
                "seq": j + 1,
                "post_ns": 3 * MS,
                "get_ns": elapsed - 3 * MS,
                "elapsed_ns": elapsed,
                "late_ns": 0,
                "error": None,
                "item": True,
                "recommendations": True,
                "post": 302,
                "get": 200,
            }
            for j in range(r.client.COUNT)
        ],
    }


def examples():
    return [example(i + 1) for i in range(8)]


def test_complete_pairs_anchor_the_direction_on_quota():
    data = examples()
    report = r.replay(data)
    assert report["eligible"] and report["repeat"]
    assert [pair["stages"] for pair in report["pairs"]] == [
        [1, 2],
        [4, 3],
        [6, 5],
        [7, 8],
    ]
    assert all(t["elapsed_ns"] == [25 * MS, 25 * MS] for t in report["pairs"])
    assert all(t["post_ns"] == [0, 0] for t in report["pairs"])
    assert report["windows"][0]["natural"]["GET"] == [1, 1, [300 * MS, 300 * MS]]


def test_median_and_nearest_rank():
    assert r.summary([]) is None
    assert r.summary(range(1, 33)) == [16.5, 31]
    assert r.summary([5]) == [5, 5]


@pytest.mark.parametrize(
    "effects,ok",
    [
        ((25, 25, 25, 0), True),
        ((30, 30, 30, -1), False),
        ((25, 24, 25, 24), False),
    ],
)
def test_comparison_uses_complete_journey(effects, ok):
    rows = examples()
    for step, delta in zip([1, 4, 6, 7], effects, strict=True):
        rows[step - 1]["duration_ns"] = r.SCHEDULE + (300 + delta) * MS
        for row in rows[step - 1]["rows"]:
            row["post_ns"] = 40 * MS
            row["elapsed_ns"] = (300 + delta) * MS
            row["get_ns"] = row["elapsed_ns"] - row["post_ns"]
    report = r.replay(rows)
    assert report["eligible"] and report["repeat"] == ok


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "item",
        "timeout",
        "lag",
        "traffic",
        "ratio",
        "loss",
        "probe",
        "no_flow",
    ],
)
def test_no_claim_with_weak_or_incomplete_controls(case):
    data = examples()
    x = data[-1]
    first = x["rows"][0]
    if case == "missing":
        first["recommendations"] = False
    elif case == "item":
        first["item"] = False
    elif case == "timeout":
        first.update(error="timeout", get=None, item=False, recommendations=False)
    elif case == "lag":
        first["late_ns"] = r.LATE + 1
        x["duration_ns"] -= first["late_ns"]
    elif case == "traffic":
        x["background"] = None
    elif case == "ratio":
        x["background"][1]["totals"][1][0] = 79
    elif case == "loss":
        x["readings"][-1]["queue"]["drops"] = 1
    elif case == "probe":
        x["readings"][-1]["health"]["Liveness"] = x["readings"][-2]["health"][
            "Liveness"
        ]
    else:
        x["readings"][-1]["queue"]["packets"] = x["readings"][-2]["queue"]["packets"]
    a = r.replay(data)
    assert not a["repeat"] and not a["eligible"]


@pytest.mark.parametrize(
    "case",
    [
        "limit",
        "counter",
        "regress",
        "order",
        "row",
        "math",
        "disclose",
        "sequence",
        "overlap",
        "extra",
    ],
)
def test_bad_private_export_cannot_be_replayed(case):
    data = examples()
    row = data[1]
    if case == "limit":
        row["readings"][0]["parent"][0] = 3000
    elif case == "counter":
        row["readings"][2]["leaf"][2] = 0
    elif case == "regress":
        row["readings"][0]["queue"]["packets"] = 1
    elif case == "order":
        row["arm"] = "A"
    elif case == "row":
        row["rows"].pop()
    elif case == "math":
        row["rows"][0]["elapsed_ns"] += 1
    elif case == "disclose":
        row["rows"][0]["session"] = "should be private"
    elif case == "sequence":
        row["rows"][0]["seq"] = 2
    elif case == "overlap":
        row["readings"][0]["start"] = 1
    else:
        row["health"] = False
    with pytest.raises(ValueError):
        r.replay(data)


def test_export_requires_completed_measurement_queue_removal_and_cleanup():
    end = [
        "log finished",
        "log delay False qdisc noqueue 0: root refcnt 2",
        "log removed replica",
        "log original identity intact",
    ]
    r.validate_cleanup(end)
    for i in range(4):
        with pytest.raises(ValueError):
            r.validate_cleanup(["log collecting"] + end[:i] + end[i + 1 :])
    with pytest.raises(ValueError):
        r.validate_cleanup([end[0], "log delay False qdisc netem", *end[2:]])
