"""Check the rendered Pod specs and replay only the published or synthetic counters."""

import json
from pathlib import Path

import pytest

from experiments.business.cfs_probe_pod import manifests
from scripts.cfs_live import assess, redact, table_rows

NAMESPACE = "cfs-probe-abcdef012345"
MODES = {
    "quiet": ("rest", "rest"),
    "app-only": ("active", "rest"),
    "aux-only": ("rest", "active"),
    "dual": ("active", "active"),
}
MEMBERS = ("server", "shipper")


@pytest.mark.parametrize("light", [False, True])
def test_render_four_restricted_pairs(light):
    ns, pods = manifests(NAMESPACE, wake_light=light)
    assert ns["kind"] == "Namespace" and ns["metadata"]["name"] == NAMESPACE
    assert (
        ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    )
    assert sorted(p["metadata"]["name"] for p in pods) == sorted(MODES)
    for pod in pods:
        assert pod["kind"] == "Pod" and pod["metadata"]["namespace"] == NAMESPACE
        spec = pod["spec"]
        assert spec["restartPolicy"] == "Never" and spec["activeDeadlineSeconds"] == 180
        assert (
            spec["automountServiceAccountToken"] is spec["enableServiceLinks"] is False
        )
        assert not any(
            spec.get(k)
            for k in ("hostNetwork", "hostPID", "hostIPC", "volumes", "initContainers")
        )
        security = spec["securityContext"]
        assert security["runAsNonRoot"] and security["runAsUser"] > 0
        assert security["seccompProfile"] == {"type": "RuntimeDefault"}
        containers = spec["containers"]
        assert tuple(c["name"] for c in containers) == MEMBERS
        assert tuple(c["command"][-1] for c in containers) == tuple(
            "light" if light and mode == "rest" else mode
            for mode in MODES[pod["metadata"]["name"]]
        )
        for c in containers:
            assert c["imagePullPolicy"] == "Never"
            assert c["image"].endswith("/recommendationservice:v0.10.3")
            assert not c.get("volumeMounts") and not c.get("ports")
            assert c["command"][:6] == ["python", "-I", "-S", "-B", "-u", "-c"]
            assert (
                c["resources"]["limits"]
                == c["resources"]["requests"]
                == {"cpu": "50m", "memory": "64Mi"}
            )
            assert c["securityContext"] == {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            }


@pytest.mark.parametrize(
    "ns", ["default", "boutique", NAMESPACE + "0", NAMESPACE.upper()]
)
def test_only_temporary_namespaces(ns):
    with pytest.raises(ValueError):
        manifests(ns)


def test_public_window_counts_but_not_verified_attribution():
    data = json.loads(
        (Path(__file__).resolve().parents[1] / "docs/CFS_LIVE.json").read_text("utf8")
    )
    assert data["pause_ms"] == 30063
    assert data["table"] == {
        "quiet": [0, 64],
        "app-only": [455, 473],
        "aux-only": [290, 312],
        "dual": [561, 572],
    }
    expected = {
        "quiet": [(0, 32, 32431), (0, 32, 33572)],
        "app-only": [(455, 455, 42210), (0, 18, 17368)],
        "aux-only": [(0, 22, 22595), (290, 290, 26330)],
        "dual": [(266, 271, 24420), (295, 301, 27363)],
    }
    report = assess(data)
    assert report["gap_pp"] == pytest.approx(100 * (455 / 473 - 290 / 312))
    assert report["gap_pp"] < 10 and report["supported"] is False
    for name, results in expected.items():
        pod = report["pods"][name]
        assert pod["same_window"] is False and pod["match"] is None
        for member, reading, (hits, periods, ms) in zip(
            MEMBERS, pod["members"], results, strict=True
        ):
            assert reading["counts"] == [hits, periods]
            assert reading["ms"] == ms
            assert reading["state"] == "unknown" and reading["reason"] == "invalid_log"
            trace = data["pods"][name][member]["process"]
            assert reading["samples"] == len(trace)
            steps = []
            for i, (t, n, p) in enumerate(trace[1:]):
                prior = trace[i]
                assert n >= prior[1] and p >= prior[2]
                if t < prior[0]:
                    steps.append(t - prior[0])
            assert reading["counter_drops"] == 0
            assert len(steps) == 3 and reading["steps_ms"] == steps


def _raw(aux_hits=60):
    start = 1_700_000_000_000
    table = ["header", "separator"]
    raw = {"pause_ms": 30000, "view": {}, "logs": {}}
    for case, modes in MODES.items():
        raw["logs"][case] = {}
        members = {}
        total = 0
        for key, mode in zip(MEMBERS, modes, strict=True):
            n = (aux_hits if case == "aux-only" else 80) if mode == "active" else 0
            total += n
            first, last = [start, 0, 5], [start + 30000, n, 105]
            members[key] = {
                "first": first,
                "last": last,
                "counts": [n, 100],
                "status": "ok",
            }
            raw["logs"][case][key] = [
                {"scope": "self", "quota_us": [5000, 100000]},
                [start - 500, 0, 5],
                [start + 500, 0, 5],
                [start + 29500, n, 105],
                [start + 30500, n, 105],
            ]
        raw["view"][case] = {"members": members}
        table.append(f"| {case} | x | y | z | {round(total / 2)}%（{total}/200） |")
    raw["table"] = "\n".join(table)
    return raw


@pytest.mark.parametrize(("hits", "supported"), [(60, True), (58, False)])
def test_matched_opposites_require_gap_at_most_ten(hits, supported):
    data = redact(_raw(hits))
    item = data["pods"]["app-only"]["server"]
    assert item["process"][0][0] == 0 and item["first"][0] == 500
    report = assess(data)
    assert report["gap_pp"] == (80 - hits) / 2
    assert report["supported"] is supported
    for case, modes in MODES.items():
        pod = report["pods"][case]
        assert pod["same_window"] and pod["match"]
        assert [m["state"] for m in pod["members"]] == [
            "high" if x == "active" else "low" for x in modes
        ]


def test_swapped_roles_keep_total_but_fail_support():
    data = redact(_raw())
    pair = data["pods"]["aux-only"]
    pair["server"], pair["shipper"] = pair["shipper"], pair["server"]
    report = assess(data)
    assert report["pods"]["aux-only"]["match"] is False
    assert report["supported"] is False


@pytest.mark.parametrize(
    "bad", ["41%（80/200）", "40%（80/0）", "40%", "110%（220/200）"]
)
def test_bad_table_cell(bad):
    with pytest.raises(ValueError):
        table_rows(_raw()["table"].replace("40%（80/200）", bad))


def test_bad_source_and_incomplete_cohort():
    raw = _raw()
    raw["logs"]["quiet"]["server"][0]["scope"] = "other"
    with pytest.raises(ValueError):
        redact(raw)
    data = redact(_raw())
    with pytest.raises(ValueError):
        assess(data | {"pause_ms": 29999})
    with pytest.raises(ValueError):
        assess(data | {"table": data["table"] | {"dual": [159, 200]}})
    del data["pods"]["quiet"]["server"]
    with pytest.raises(ValueError):
        assess(data)


@pytest.mark.parametrize(
    "change",
    [
        {"first": [False, 0, 5]},
        {"last": [180001, 80, 105]},
        {"last": [500, 80, 105]},
        {"quota_us": [10000, 100000]},
        {"counts": [81, 100]},
        {"process": [[0, 0, 5]]},
    ],
)
def test_inconsistent_member(change):
    data = redact(_raw())
    data["pods"]["app-only"]["server"].update(change)
    with pytest.raises(ValueError):
        assess(data)
