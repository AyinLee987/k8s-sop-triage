"""R334 priority checks on synthetic pairs."""

import pytest

from scripts.path_priority import suggest


@pytest.mark.parametrize(
    ("slow", "stable", "service", "basis"),
    [
        (set(), {("a", "c")}, None, "no_slow_pair"),
        ({("a", "b")}, set(), None, "no_control"),
        ({("a", "b")}, {("c", "d"), ("a", "a")}, None, "no_control"),
        ({("a", "b"), ("b", "a")}, {("a", "b")}, None, "no_control"),
        ({("a", "b")}, {("a", "c"), ("c", "b")}, None, "both_stable"),
        ({("a", "b")}, {("c", "a"), ("a", "d")}, "b", "opposite"),
        ({("a", "b"), ("b", "a")}, {("b", "c"), ("b", "a")}, "a", "opposite"),
        ({("a", "b"), ("c", "a")}, set(), "a", "shared"),
        ({("a", "b"), ("c", "a"), ("d", "a")}, {("a", "e")}, "a", "shared"),
        ({("a", "b"), ("c", "d")}, {("a", "e")}, None, "conflict"),
        ({("a", "b"), ("b", "c"), ("c", "a")}, set(), None, "conflict"),
        ({("a", "b"), ("b", "c"), ("c", "d")}, {("d", "e")}, None, "conflict"),
    ],
)
def test_suggest(slow, stable, service, basis):
    expected = {"service": service, "basis": basis}
    for edges in (slow, {(b, a) for a, b in slow}):
        for controls in (stable, {(b, a) for a, b in stable}):
            assert suggest(edges, controls) == expected
