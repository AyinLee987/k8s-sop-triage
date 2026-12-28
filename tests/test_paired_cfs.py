"""Offline, deterministic controls. No user traces, scenario keys, kubelets or model calls."""

import json
from collections import Counter

import pytest

from scripts import paired_cfs as audit
from scripts import pod_metrics as pm
from scripts import validate_injection as vi

POD = "orders-a-1"
OTHER = "orders-a-2"
BASE = 1735732800000
HOST = "10.2.1.7"
ALT = "10.2.1.8"
NAMES = ("app", "log")
GOOD = (
    "aligned",
    "swap",
    "side_later",
    "same_counts",
    "idle",
    "idle_later",
    "replicas",
)
ONE_BAD = (
    "missing",
    "never",
    "no_quota",
    "no_quota_one",
    "duplicate",
    "reset",
    "restart",
    "stale",
    "missing_ts",
    "hit_shift",
    "impossible",
    "missing_id",
    "stale_id",
    "cpu_conflict",
    "invalid",
    "precision",
    "seconds",
    "micros",
    "overflow",
    "wrong_host",
    "duplicate_host",
    "dropped",
    "frozen",
    "new_cgroup",
    "half",
    "fraction",
)
BOTH_BAD = ("moved", "new_uid", "shared", "host_missing", "pod_dropped")
CASES = GOOD + ONE_BAD + BOTH_BAD


def _text(case, side, pod, name, token):
    bad = name == "log"
    if bad and (
        case in ("never", "no_quota") or (side and case in ("missing", "no_quota_one"))
    ):
        return []
    tag = f"cri-containerd-{token}.scope"
    stamp = BASE + side * 20000
    if bad and case in ("side_later", "same_counts", "idle_later"):
        stamp += 4000
    dh = 4 if bad == (case != "swap") else 0
    dp = 100
    if case == "same_counts":
        dh = 2
    if bad and case.startswith("idle"):
        dh = dp = 0
    p, h = 500 + dp * side, 20 + dh * side
    if bad:
        if case == "precision":
            p = 2**53 - 100 + 100 * side
        if case == "seconds":
            stamp //= 1000
        if case == "micros":
            stamp *= 1000
        if case == "overflow":
            stamp += 2**62
        if case == "stale_id":
            tag = "b" * 64
        if side:
            if case == "frozen":
                stamp = BASE
            if case == "new_cgroup":
                tag = token
            if case == "stale":
                tag = "c" * 64
            p = {"reset": 450, "invalid": "NaN", "fraction": 600.5}.get(case, p)
            h = 121 if case == "impossible" else h
    labels = f'namespace="demo",pod="{pod}",container="{name}"'
    result = []
    for kind, value in ((pm.PERIODS, p), (pm.THROTTLED, h), (pm.USAGE, 100 + side)):
        if bad and case == "half" and kind == pm.PERIODS:
            continue
        group = "/kubepods/" + tag
        when = " " + str(stamp)
        if bad and side:
            if case == "missing_ts":
                when = ""
            if case == "missing_id":
                group = ""
            if case == "cpu_conflict" and kind == pm.USAGE:
                group = "/disagree"
            if case == "hit_shift" and kind == pm.THROTTLED:
                when = " " + str(stamp + 1)
        result.append(f'{kind}{{{labels},id="{group}"}} {value}{when}')
        if kind == pm.PERIODS and bad and side and case == "duplicate":
            result.append(result[-1])
    return result


def observe(case, side):
    hosts = {HOST: [], ALT: []}
    inventory = []
    for i, pod in enumerate((POD, OTHER) if case == "replicas" else (POD,)):
        if case == "pod_dropped" and side:
            continue
        host = ALT if i or (case == "moved" and side) else HOST
        names = list(NAMES)
        if side and case == "dropped":
            names.remove("log")
        spec = {
            "host": host,
            "cpu_limit_m": 500,
            "mem_limit_mi": 128,
            "uid": pod + ("changed" if case == "new_uid" and side else "initial"),
            "containers": names,
            "limited": ["app"] if case.startswith("no_quota") else names,
            "name": pod,
            "instances": [],
        }
        inventory.append(spec)
        for j, name in enumerate(names):
            token = f"{2 * i + j + 1:064x}"
            if case == "shared":
                token = f"{1:064x}"
            restarts = int(bool(case == "restart" and side and j))
            spec["instances"].append((name, "containerd://" + token, restarts))
            lines = _text(case, side, pod, name, token)
            if case == "duplicate_host" and j and side:
                hosts[ALT].extend(lines)
            hosts[ALT if case == "wrong_host" and j and side else host].extend(lines)
    if case == "host_missing" and side:
        hosts.pop(HOST)
    return inventory, {host: "\n".join(lines) for host, lines in hosts.items()}


def expected(case):
    # Independent literal end counters for each good series. All series start at 20/500.
    ends = {
        "aligned": ((20, 600, 0), (24, 600, 0)),
        "swap": ((24, 600, 0), (20, 600, 0)),
        "side_later": ((20, 600, 0), (24, 600, 4000)),
        "same_counts": ((22, 600, 0), (22, 600, 4000)),
        "idle": ((20, 600, 0), (20, 500, 0)),
        "idle_later": ((20, 600, 0), (20, 500, 4000)),
        "replicas": ((20, 600, 0), (24, 600, 0)),
    }
    truth = {}
    for pod in (POD, OTHER) if case == "replicas" else (POD,):
        for name, entry in zip(
            NAMES,
            ends.get(case, (None, None) if case in BOTH_BAD else ((20, 600, 0), None)),
            strict=True,
        ):
            item = None
            if entry:
                h, p, offset = entry
                item = {
                    "first": [BASE + offset, 20, 500],
                    "last": [BASE + 20000 + offset, h, p],
                    "counts": [h - 20, p - 500],
                    "status": "ok" if p > 500 else "no_periods",
                }
            truth[pod, name] = item
    return truth


def _old(snapshot, by_container):
    _, texts = snapshot
    out = vi._Scrape()
    out.nodes.update(texts)
    for host, text in texts.items():
        for key, row in pm.parse(text, "demo", by_container).items():
            if key in out:
                out.sources[key] = None
            else:
                out[key], out.sources[key] = row, host
    return out


def check(case):
    truth = expected(case)
    a, b = observe(case, 0), observe(case, 1)
    actual = audit.paired("demo", a, b)
    assert set(actual) == {pod for pod, _ in truth}
    stats = Counter(cases=1)
    # Same validity gates, different retention policy. Decide from member records before consulting the key.
    strict = {}
    for pod, report in actual.items():
        observed = report["members"]
        if (
            all("first" in item for item in observed.values())
            and len({(r["first"][0], r["last"][0]) for r in observed.values()}) == 1
        ):
            strict.update({(pod, name): item for name, item in observed.items()})
    assert all(truth[key] == item for key, item in strict.items())
    stats["common_only"] += len(strict)
    for pod, row in actual.items():
        assert set(row["members"]) == set(NAMES)
        total = {
            "aligned": [4, 200],
            "swap": [4, 200],
            "idle": [0, 100],
            "replicas": [4, 200],
        }.get(case)
        if total:
            assert row["counts"] == total
            assert row["window_ms"] == [BASE, BASE + 20000]
            stats["synchronous"] += 1
        else:
            assert "counts" not in row and "window_ms" not in row
            stats["withheld"] += 1
        for name, item in row["members"].items():
            target = truth[pod, name]
            if target:
                assert item == target
                stats["valid"] += 1
            else:
                assert set(item) == {"status"} and item["status"] not in (
                    "ok",
                    "no_periods",
                )
                stats["invalid"] += 1
    public = json.dumps(actual, allow_nan=False)
    assert not any(
        s in public
        for s in (HOST, ALT, "kubepods", "containerd", "0000000000" * 5, "initial")
    )
    # On good controls compare the two unmodified public views, including their actual aggregation scopes.
    containers = vi.throttling(_old(a, True), _old(b, True), 20)
    if case in GOOD:
        dashboard = pm.table(a[0], _old(a, False), _old(b, False), 20)
        stats["clean_cases"] += 1
        for name in NAMES:
            hits, periods = map(
                sum,
                zip(
                    *(v["counts"] for (pod, n), v in truth.items() if n == name),
                    strict=True,
                ),
            )
            old = containers[f"orders/{name}"]
            assert old["throttled"] == f"{hits}/{periods}"
            stats["old_container_groups"] += 1
        for pod in actual:
            line = next(
                l for l in dashboard.splitlines() if l.startswith("| " + pod + " |")
            )
            value = "0/100" if case.startswith("idle") else "4/200"
            assert "（" + value + "）" in line
            stats["old_pods"] += 1
            if case in ("side_later", "same_counts"):
                assert "各计数序列的采样端点不一致" in dashboard
                stats["old_flagged"] += 1
            else:
                assert "2025-01-01T12:00:00.000Z" in dashboard
                stats["old_active_window"] += 1
    else:
        for (_, name), item in truth.items():
            observed = containers.get("orders/" + name, {}).get("throttled")
            if item:
                stats["legacy_match" if observed == "0/100" else "legacy_other"] += 1
            elif observed is not None:
                stats["legacy_outside_contract"] += 1
            else:
                stats["legacy_withheld"] += 1
    return stats


@pytest.mark.parametrize("case", CASES)
def test_counters_have_independent_expected_endpoints(case):
    check(case)


def test_conflict_loses_the_other_series_in_pod_first_parsing():
    a, b = observe("duplicate", 0), observe("duplicate", 1)
    assert pm.PERIODS not in _old(b, False)[POD]
    assert audit.paired("demo", a, b)[POD]["members"]["app"]["counts"] == [0, 100]


@pytest.mark.parametrize(
    ("case", "status"),
    [
        ("no_quota", "no_quota_sample"),
        ("never", "missing_metric"),
        ("reset", "counter_reset"),
        ("duplicate", "invalid_counter"),
        ("idle_later", "no_periods"),
        ("precision", "unsafe_integer"),
        ("new_cgroup", "series_changed"),
        ("shared", "ambiguous_series"),
        ("restart", "identity_changed"),
        ("seconds", "bad_time_unit"),
        ("hit_shift", "window_mismatch"),
    ],
)
def test_reasons(case, status):
    out = audit.paired("demo", observe(case, 0), observe(case, 1))
    assert out[POD]["members"]["log"]["status"] == status


def test_ambiguous_inventory_is_never_silently_collapsed():
    a, b = observe("aligned", 0), observe("aligned", 1)
    b[0].append(b[0][0])
    with pytest.raises(ValueError, match="ambiguous"):
        audit.paired("demo", a, b)


def test_namespace_and_infrastructure_exclusion():
    a, b = observe("swap", 0), observe("swap", 1)
    for _, texts in (a, b):
        raw = texts[HOST]
        texts[HOST] += "\n" + "\n".join(
            [
                raw.replace("demo", "other"),
                raw.replace('"app"', '"POD"').replace('"log"', '""'),
            ]
        )
    assert audit.paired("demo", a, b)[POD]["counts"] == [4, 200]


def test_same_runtime_id_using_two_distinct_valid_paths_never_counts_twice():
    a, b = observe("shared", 0), observe("shared", 1)
    token = f"{1:064x}"
    for _, texts in (a, b):
        texts[HOST] = "\n".join(
            line.replace("cri-containerd-" + token + ".scope", token)
            if 'container="app"' in line
            else line
            for line in texts[HOST].splitlines()
        )
    result = audit.paired("demo", a, b)[POD]
    assert all(
        item == {"status": "ambiguous_series"} for item in result["members"].values()
    )
    assert "counts" not in result


def test_unknown_container_blocks_total_but_does_not_invalidate_siblings():
    a, b = observe("aligned", 0), observe("aligned", 1)
    for _, texts in (a, b):
        texts[HOST] += "\n" + "\n".join(
            l.replace('container="app"', 'container="extra"').replace(
                f"{1:064x}", f"{9:064x}"
            )
            for l in texts[HOST].splitlines()
            if 'container="app"' in l
        )
    result = audit.paired("demo", a, b)[POD]
    assert result["status"] == "undeclared_container" and "counts" not in result
    assert result["members"]["log"]["counts"] == [4, 100]


@pytest.mark.parametrize("case", ONE_BAD)
def test_app_failure_does_not_erase_healthy_sibling(case):
    a, b = observe(case, 0), observe(case, 1)
    rename = {"log": "app", "app": "log"}
    for pods, texts in (a, b):
        for pod in pods:
            for key in ("containers", "limited"):
                pod[key] = [rename[n] for n in pod[key]]
            pod["instances"] = [(rename[n], c, r) for n, c, r in pod["instances"]]
        for h, s in texts.items():
            texts[h] = (
                s.replace('"log"', '"temp"')
                .replace('"app"', '"log"')
                .replace('"temp"', '"app"')
            )
    result = audit.paired("demo", a, b)[POD]
    assert result["members"]["log"] == expected(case)[POD, "app"]
    assert "counts" not in result["members"]["app"] and "counts" not in result


if __name__ == "__main__":
    print(dict(sum((check(case) for case in CASES), Counter())))
