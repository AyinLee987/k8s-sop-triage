"""Negative controls for the offline quota crossover, including a false improvement."""

import pytest

from scripts import quota_cross as q


def data():
    records = []
    for phase, assign in enumerate(q.plan()):
        for pod, arm in assign.items():
            offset = phase * 100
            origin = 1700000000000 + offset * 930

            def point(n, start=origin):
                return {
                    "first": [start + 5000, 0, 100],
                    "last": [start + 22000, n, 200],
                    "counts": [n, 100],
                    "status": "ok",
                }

            def event(i, base=origin, mark=offset):
                return {
                    "i": mark + i,
                    "at": base + i * 930,
                    "mono": (base + i * 930) * 1_000_000,
                    "end": base + i * 930 + 100,
                }

            r = {
                "phase": phase,
                "pod": pod,
                "arm": arm,
                "marks": {"reader": offset, "shipper": offset},
                "members": {
                    "reader": point(0),
                    "server": point(0 if arm == "service" else 25),
                    "shipper": point(0 if arm == "side" else 80),
                },
                "parent": point(0),
                "reader": [
                    dict(
                        event(i),
                        ok=6,
                        catalog=6,
                        elapsed_us=[5000 if arm == "service" else 55000] * 6,
                        late_us=[0] * 6,
                    )
                    for i in range(1, 35)
                ],
                "shipper": [dict(event(i), cpu_us=12001) for i in range(1, 35)],
            }
            records.append(r)
    return records


def test_real_effect_must_repeat_in_both_views_without_double_counting():
    records = data()
    out = q.audit(records)
    assert out["continue"]
    assert len(out["cells"]) == 9 and sum(r["requests"] for r in out["cells"]) == 1296
    for group in ["by_phase", "by_pod"]:
        assert len(out[group]["pairs"]) == 3
        assert all(
            p["service_us"] == 50000 and p["side_us"] == 0 for p in out[group]["pairs"]
        )


@pytest.mark.parametrize(
    "problem",
    [
        "drift",
        "late",
        "rpc",
        "backlog",
        "shipper_late",
        "shipper_work",
        "clock_reversed",
        "parent_window",
        "reader_throttle",
        "parent_throttle",
        "server_window",
    ],
)
def test_keep_raw_contrast_but_stop_if_unreliable(problem):
    r = data()
    a = r[0]
    if problem == "drift":
        for v in a["reader"][6:18]:
            v["elapsed_us"] = [v["elapsed_us"][0] + 20000] * 6
    elif problem == "late":
        a["reader"][-1]["late_us"][0] = 100001
    elif problem == "rpc":
        a["reader"][1]["ok"] = 5
    elif problem == "backlog":
        a["reader"][3]["elapsed_us"][0] = 930000
    elif problem == "shipper_late":
        a["shipper"][3]["mono"] += 100000001
    elif problem == "shipper_work":
        a["shipper"][3]["cpu_us"] = 11999
    elif problem == "clock_reversed":
        a["shipper"][3]["end"] = 0
    elif problem == "parent_window":
        a["parent"] = {"status": "missing"}
    elif problem == "server_window":
        a["members"]["server"]["first"][0] -= 9000
    else:
        row = a["parent"] if problem == "parent_throttle" else a["members"]["reader"]
        row["counts"][0] = row["last"][1] = 1
    report = q.audit(r)
    assert problem in report["cells"][0]["issues"]
    assert not report["continue"]


@pytest.mark.parametrize("fault", ["duplicate", "schedule", "tamper", "gap"])
def test_reject_broken_records(fault):
    r = data()
    if fault == "duplicate":
        r[2] = r[3]
    if fault == "schedule":
        r[1]["arm"] = "other"
    if fault == "tamper":
        r[3]["parent"]["counts"][0] = 1
    if fault == "gap":
        r[4]["reader"].pop(15)
    with pytest.raises(ValueError):
        q.audit(r)


def test_sidecar_can_look_like_a_fix():
    r = data()
    for record in r:
        if record["arm"] == "side":
            for e in record["reader"]:
                e["elapsed_us"] = [30000] * 6
    out = q.audit(r)
    assert (
        not out["by_pod"]["pass"]
        and not out["by_phase"]["pass"]
        and not out["continue"]
    )


def test_parent_must_match_uid_and_empty_container():
    def page(i):
        tag = '{namespace="tmp",pod="east",container="",id="/kubepods-burstable-podab_cd.slice"}'
        return "\n".join(
            f"{metric}{tag} {n} {10000 + i}"
            for metric, n in [(q.pm.PERIODS, 10 + i), (q.pm.THROTTLED, 2)]
        )

    a, b = page(0), page(1)
    assert q.parent("tmp", "east", "ab-cd", a, b)["counts"] == [0, 1]
    assert q.parent("tmp", "east", "ab-zz", a, b)["status"] == "missing_metric"
    for bad in [
        b.replace('=""', '="POD"'),
        b + "\n" + b,
        a,
        b.replace(" 11 ", " 11.0000000000000001 "),
    ]:
        assert "counts" not in q.parent("tmp", "east", "ab-cd", a, bad)


def test_replay_public_experiment_preserves_failure_gate():
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "docs/QUOTA_CROSS.json"
    analysis = q.audit(json.loads(path.read_text(encoding="utf8")))
    cells = analysis["cells"]
    assert sum(c["ok"] for c in cells) == sum(c["requests"] for c in cells) == 1296
    assert (
        sum(c["observed_ok"] for c in cells)
        == sum(c["observed"] for c in cells)
        == 2946
    )
    assert all("parent_window" in c["issues"] for c in cells)
    assert [(c["phase"], c["pod"]) for c in cells if "drift" in c["issues"]] == [
        (0, "south"),
        (2, "east"),
    ]
    assert [p["service_us"] for p in analysis["by_pod"]["pairs"]] == [
        85447.5,
        102212.25,
        91627.5,
    ]
    assert [p["side_us"] for p in analysis["by_phase"]["pairs"]] == [
        -20274.75,
        -21858,
        47497,
    ]
    assert not analysis["continue"]
    # Observed dashboard ratios include the load generator. Compare, never merge windows.
    for phase in range(3):
        rows = {c["arm"]: c for c in cells if c["phase"] == phase}

        def ratio(c):
            hits, total = map(sum, zip(*(c["counts"][k] for k in q.NAMES), strict=True))
            return hits / total

        assert ratio(rows["side"]) < ratio(rows["service"])
        assert rows["side"]["median_us"] > rows["service"]["median_us"]
