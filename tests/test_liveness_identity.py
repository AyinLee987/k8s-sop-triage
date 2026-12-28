"""Synthetic continuity-gate contrasts. Keep the extra epoch out of the old decision."""

import math
from dataclasses import replace

import pytest

from scripts import liveness_identity as li

TESTS = {"node": ["single_node", "name", "version", "ready"], "targets": []}
POD = [
    "single_pod",
    "node",
    "running",
    "active",
    "namespace",
    "single_container",
    "name",
    "ready",
    "started_at",
    "id_set",
    "period",
    "port",
    "pod_host",
    "timeout",
]
CHECKS = [
    "targets",
    *("node." + k for k in TESTS["node"]),
    *(r + "." + k for r in li.TARGETS for k in POD),
]
FIELDS = [
    "node.uid",
    "node.boot",
    *(
        r + "." + k
        for r in li.TARGETS
        for k in ("pod", "uid", "container", "cid", "restarts", "launch", "image")
    ),
]
BASE = li.Reading(dict.fromkeys(CHECKS, True), dict.fromkeys(FIELDS, "first"), 10.0)


@pytest.mark.parametrize("item", CHECKS)
@pytest.mark.parametrize("when", ["before", "after"])
def test_blocked_predicate(item, when):
    changed = replace(BASE, tests={**BASE.tests, item: False})
    pair = (changed, BASE) if when == "before" else (BASE, changed)
    assert li.guard(BASE, *pair, 20) == [when + "." + item]
    assert not li.old(BASE, *pair, 20)


@pytest.mark.parametrize("item", FIELDS)
@pytest.mark.parametrize("when", ["since", "within"])
def test_identity(item, when):
    changed = replace(BASE, identity={**BASE.identity, item: "second"})
    pair = (changed, changed) if when == "since" else (BASE, changed)
    assert li.guard(BASE, *pair, 20) == [when + "." + item]


@pytest.mark.parametrize("clock", [0, -1, 10.0])
def test_local_time(clock):
    assert li.guard(BASE, BASE, BASE, clock) == ["clock.range"]


def test_tiny_change_and_recovery():
    changed = replace(BASE, started=math.nextafter(10.0, 11.0))
    assert li.guard(BASE, changed, BASE, 20) == ["since.started", "within.started"]
    assert li.guard(BASE, changed, changed, 20) == ["since.started"]
    assert li.guard(BASE, BASE, changed, 20) == ["within.started"]


def test_multiple_triggers():
    changed = replace(
        BASE,
        tests={**BASE.tests, "cart.ready": False, "redis.period": False},
        identity={**BASE.identity, "node.boot": "new"},
        started=12.0,
    )
    assert li.guard(BASE, changed, BASE, 11) == [
        "before.cart.ready",
        "before.redis.period",
        "since.node.boot",
        "since.started",
        "within.node.boot",
        "within.started",
        "clock.range",
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("10", "ok"),
        ("1.0e1", "ok"),
        ("12", "ok"),
        ("NaN", "invalid"),
        ("-1", "invalid"),
        ("bad", "invalid"),
    ],
)
def test_other_endpoint_is_auxiliary(value, expected):
    text = "process_start_time_seconds " + value
    t, outcome = li.auxiliary(text)
    assert outcome == expected
    if expected == "ok":
        assert t == float(value)
    assert li.guard(BASE, BASE, BASE, 20) == []
    assert li.auxiliary(text + "\n" + text) == (None, "duplicate")
    assert li.auxiliary("") == (None, "absent")


def test_absent_identity_not_equal():
    assert li.guard(
        BASE,
        BASE,
        replace(
            BASE, identity={k: v for k, v in BASE.identity.items() if k != "cart.uid"}
        ),
        11,
    ) == ["within.cart.uid"]
