from inspect import signature

import pytest

from scripts import handoff_acceptance as trial

R = "recommendationservice"
C = "cartservice"
A = [[[R], "primary", "app"]]
B = [[[R], "secondary", "network"]]
CPU = [[[C], "secondary", "cpu"]]
U = [[[R], "primary", "unknown"]]


def choose(old, new, other=None, targets=(R,), direction=None):
    row = trial.decide(old, new, other, targets, direction)
    return [p for p, f in row.items() if f]


def test_boundary():
    assert list(signature(trial.decide).parameters) == [
        "old",
        "new",
        "sibling",
        "targets",
        "direction",
    ]


def test_preserve_and_flip():
    assert choose(B + CPU, A + CPU, CPU + A, direction="app") == ["all", "agree", "T"]
    assert choose(B + CPU, A, A, direction="app") == ["all", "agree"]
    assert choose(B + CPU, A + CPU, A + CPU) == ["all", "agree"]
    assert choose(B + CPU, A + CPU, direction="network") == ["all"]
    assert choose(B, B, direction="app") == ["all", "P", "M"]
    assert choose(A, A, direction="app") == ["all", "P", "M", "V", "T"]
    assert choose(U, A) == ["all", "P", "M", "V", "T"]
    assert choose(A, U) == ["all"]
    assert choose(U, U) == ["all", "P"]
    assert choose(CPU, A, direction="app") == ["all"]


@pytest.mark.parametrize("targets", [(), (C, R), (C,)])
def test_slow_not_unique_or_absent(targets):
    assert choose(U, A, A, targets) == ["all", "agree", "P"]


@pytest.mark.parametrize(
    "x",
    [
        [],
        A + A,
        [[[R, C], "primary", "app"]],
        [[[R], None, None]],
        [[[], None, "app"]],
        [[["none"], None, "app"]],
    ],
)
def test_unreadable(x):
    assert choose(A, x, x) == ["all"]
    assert choose(x, A, A) == ["all"]
    assert choose(A, None) == []


def test_agree_ignores_role():
    assert choose(A, A, [[[R], "secondary", "app"]]) == [
        "all",
        "agree",
        "P",
        "M",
        "V",
        "T",
    ]


def test_ledger():
    batches = trial.select()
    assert trial.h.digest(batches) == trial.CHOICES
    assert len(batches["G"]) == len(batches["F"]) == 19
    assert batches["G"]["318-H01"]["take"]["all"] == [False, False]
    assert batches["F"]["318-H01"]["take"]["all"] == [True, True]
    for k, x in batches["G"].items():
        if not k.startswith("318-"):
            assert x == batches["F"][k]
        if x["tcp"] is None:
            assert x["take"]["M"] == x["take"]["V"] == x["take"]["T"]
