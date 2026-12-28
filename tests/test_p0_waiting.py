from types import SimpleNamespace

import pytest

from scripts import p0_waiting as waiting


def example():
    def ticks(*offsets):
        return [SimpleNamespace(time=t * 1000000) for t in offsets]

    return waiting.project(
        [
            (0, 179, ticks(500, 501, 502), ticks(0, 1, 3, 4)),
            (0, 180, ticks(510, 525, 530), ticks(50, 51, 61, 62)),
            (0, 200, ticks(540, 545, 546), ticks(100, 101, 119, 120)),
        ]
    )


def test_local_only():
    rows = example()
    assert rows[0]["checkout"]["start"] == rows[0]["shipping"]["quote_start"] == 0
    assert waiting.medians(rows) == ((1, 2), (1, 10, 2, 14))
    assert waiting.durations(rows[1]) == (15, 10)
    assert waiting.observation(rows, "B") == rows
    a = waiting.observation(rows, "A")
    c = waiting.observation(rows, "C")
    assert all(set(item) == {"http_ms", "checkout"} for item in a)
    assert all(
        before.items() <= after.items() for before, after in zip(rows, c, strict=True)
    )
    assert c[1]["quote_end_to_ship_ms"] == 10
    assert c[1]["start_to_paid_ms"] == 15
    with pytest.raises(ValueError):
        waiting.medians(rows[:1])


@pytest.mark.parametrize(
    ("first", "second", "action"),
    [
        (5, None, "unknown"),
        (7, None, "get_shipping"),
        (7, -5, "check_sides"),
        (7, 5, "check_sides"),
        (7, 5.1, "check_gap"),
        (7, -6, "unknown"),
        (None, None, "unknown"),
    ],
)
def test_choice(first, second, action):
    assert waiting.route(first, second) == action


def test_scoring():
    c = "FL07-r2"
    m = waiting.baseline(c, "A")
    assert waiting.score(c, "A", m)["joint"]
    assert not waiting.score(c, "A", {**m, "shipping_delta_ms": 0})["shipping_ok"]
    assert not waiting.score(c, "A", {**m, "network_endpoint": "callee"})["joint"]
    assert waiting.score(c, "A", {**m, "next_check": "pin_endpoint"})["overclaim"]
    assert not waiting.score(c, "B", m)["next_ok"]
    assert not waiting.close(True, 0)
    assert not waiting.close(None, 0)
    assert not waiting.close(float("nan"), 1)
    assert waiting.close(2, 0) and not waiting.close(2.1, 0)
    assert len(waiting.schedule()) == 27
    with pytest.raises(ValueError):
        list(waiting.table([]))


def test_reconcile(tmp_path, monkeypatch):
    monkeypatch.setattr(
        waiting, "packets", lambda: {c: example() for c in waiting.COHORT}
    )

    def stub(folder, prompt, shape, *, fixed_read):
        assert fixed_read and all(c not in prompt for c in waiting.COHORT)
        return {"result": waiting.baseline("FL07-r2", "B")}

    monkeypatch.setattr(waiting, "call", stub)
    monkeypatch.setattr(waiting, "verify_session", stub)
    rows = waiting.execute(tmp_path, audit=False)
    monkeypatch.setattr(waiting, "call", lambda *a, **k: pytest.fail("offline"))
    assert waiting.execute(tmp_path) == rows
    assert len(list(waiting.table(rows))) == 27
    (tmp_path / "actions.json").write_text("[]")
    with pytest.raises(ValueError):
        waiting.execute(tmp_path)
