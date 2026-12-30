"""Test sampling bounds, identities, failures and the independent app clock."""

import pytest

from experiments.business import probe_timing_observer as p


def pods():
    return [
        {
            "metadata": {"namespace": "boutique", "labels": {"app": k}},
            "spec": {"containers": [{"livenessProbe": {"grpc": {"port": v}}}]},
            "status": {"podIP": f"10.244.0.{i + 4}"},
        }
        for i, (k, v) in enumerate(p.fixture.PORTS.items())
    ]


def test_registered_endpoints_only():
    group = pods()
    compile(p.program(group), "observer", "exec")
    for wrong in (group[1:], group + [group[1]]):
        with pytest.raises(ValueError):
            p.endpoints(wrong)
    group[0]["status"]["podIP"] = "127.0.0.1"
    with pytest.raises(ValueError):
        p.endpoints(group)


def test_distinguish_100ms_from_over_100ms_and_missing():
    batch = {
        "start": 1000,
        "end": 1133,
        "rows": [
            [turn, name, turn < 11, 100_000_000 + turn, 12 * turn + 0.1 * j]
            for turn in range(12)
            for j, name in enumerate(sorted(p.fixture.PORTS))
        ],
    }
    assert p.summarize(batch)["cartservice"] == {
        "failed": 1,
        "success": 11,
        "slow": 10,
        "median_ms": 100.0,
    }
    for row in batch["rows"]:
        row[2] = False
    assert p.summarize(batch)["cartservice"]["median_ms"] is None
    batch["rows"].pop()
    with pytest.raises(ValueError):
        p.summarize(batch)


def test_intervention_requires_both_actual_and_scheduled_wait():
    events = [
        [
            method,
            n,
            1100 if n % 17 == 0 else 590,
            n * 10**9,
            1100_000_000 if n % 17 == 0 else 590_000_000,
            True,
            False,
        ]
        for method in ("business", "health")
        for n in range(1, 23)
    ]
    v = p.activity(events, 1, 22, "app")
    assert v["health"]["calls"] == 22 and v["business"]["long"] == 1
    with pytest.raises(ValueError):
        p.activity(events, 1, 22, "network")
    events[-1][4] = 0
    with pytest.raises(ValueError):
        p.activity(events, 1, 22, "app")
    for e in events:
        e[1] = e[2] = e[4] = 0
    assert p.activity(events, 1, 22, "network")["health"]["delayed"] == 0
