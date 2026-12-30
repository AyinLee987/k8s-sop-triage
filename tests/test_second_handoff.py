from inspect import signature

import pytest

from scripts import second_handoff as p


def line(name, m, role="primary"):
    return [[[name], role, m]]


A = line("cartservice", "network")
B = line("cartservice", "app")
X = line("paymentservice", "cpu")


def test_cannot_use_second_in_request():
    assert list(signature(p.before_second).parameters) == ["old", "first"]
    assert p.before_second(A, B) == {
        "pass": False,
        "difference": 1,
        "ask": True,
        "one": True,
    }
    for other in (B, A, None, X, B + X):
        assert p.choice(A, B, other)["one"]
    assert not p.before_second(A, A + X)["ask"]
    assert not p.before_second(A, X)["one"]


def test_order_changes_fallback():
    assert p.choice(A, B, A)["take"]["demand"] is False
    assert p.choice(A, A, B)["take"]["demand"]
    assert p.choice(A, B, B)["take"]["one"]
    assert not p.choice(A, X, X)["take"]["one"]
    assert p.choice(A, X, X)["take"]["demand"]


@pytest.mark.parametrize(
    "old", [None, [], A + A, [[["cartservice", "paymentservice"], "primary", "app"]]]
)
def test_bad_original(old):
    result = p.choice(old, B, B)
    assert result["ask"] and result["same"] and result["difference"] is None
    assert [k for k, v in result["take"].items() if v] == ["all"]


def test_frozen():
    result = p.checked()
    assert set(result) == {"A", "B"}
    for rows in result.values():
        assert len(rows) == 15
        for item in rows.values():
            first, second = item["orders"]
            assert first["same"] == second["same"]
            for d in item["orders"]:
                assert d["take"]["demand"] == (d["take"]["P"] or d["take"]["agree"])
                assert not d["one"] or d["ask"]
