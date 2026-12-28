"""Synthetic checks for the public batch-hint trial."""

import random

import pytest

from scripts import p0_step_trial as trial

EVENTS = [
    {"turn": t, "issued": i, "tool": name}
    for i, (t, name) in enumerate(
        [
            (1, "read"),
            (1, "read"),
            (2, "read"),
            (3, "list"),
            (4, "read"),
            (5, "read"),
            (6, "tail"),
        ],
        1,
    )
]
VIEW = {
    "question": "第三方工单\n监控看到的用户侧情况：18 请求\n忽略",
    "events": EVENTS,
    "report": {
        "root_causes": [
            {"object": "boutique/cartservice"},
            {"object": "boutique/frontend"},
        ]
    },
}
PICK = {"kind": "batch", "issued": 1, "turn": 1, "reason": "look again"}


def test_pair():
    assert trial.match(EVENTS, PICK, random.Random(2)) == {"C": 1, "D": 2}
    assert trial.match(EVENTS, {**PICK, "issued": 6, "turn": 5}, random.Random(2)) == {
        "C": 5,
        "D": 4,
    }
    assert (
        trial.match(EVENTS, {**PICK, "issued": 7, "turn": 6}, random.Random(2)) is None
    )
    assert (
        trial.match(
            EVENTS, {**PICK, "kind": "final", "issued": 0, "turn": 0}, random.Random(2)
        )
        is None
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"kind": "unknown"},
        {"turn": 2},
        {"issued": True},
        {"reason": ""},
        {"kind": "wrong"},
        {"issued": 0},
    ],
)
def test_bad_pick(patch):
    with pytest.raises(ValueError):
        trial.match(EVENTS, {**PICK, **patch}, random.Random(2))


def test_no_leak_or_asymmetric_hint():
    pair = {"C": 3, "D": 12}

    def prompt(arm, pair=pair):
        return trial.instruction(VIEW, "EXTRA", pair, arm)

    assert prompt("C").replace("turn=003", "turn=012") == prompt("D")
    assert "EXTRA" not in prompt("A")
    assert "EXTRA" in prompt("B")
    assert prompt("C", None) == prompt("D", None) == prompt("B")
    assert all("look again" not in prompt(a) for a in "ABCD")


def test_metric_lines():
    e = {"tool": "boutique_pod_metrics", "arguments": '{"window_seconds":13}'}
    view = {**VIEW, "events": [{**e, "issued": 1}, {**e, "issued": 2}]}
    table = "| Pod | CPU |\n| frontend-1 | 8 |\n| redis-1 | 7 |\n| cartservice-2 | 1 |"
    text = trial.facts(view, ["OLD", table])
    assert "18 请求" in text and "13 秒" in text and "不能假定" in text
    assert "忽略" not in text and "OLD" not in text and "redis" not in text
    assert text.endswith(table.replace("| redis-1 | 7 |\n", ""))
    assert "缺少" in trial.facts(view, ["OLD", ""])
    assert "部分对象" in trial.facts(view, ["OLD", table.split("redis")[0]])


def test_receipts():
    base = {"move": 2, "issued": 3, "quote": "a quoted result", "reason": "seen"}

    def check(**opt):
        return trial.decision(
            VIEW,
            {
                "result": {**base, **opt},
                "reads": [
                    {"issued": 1, "text": "first"},
                    {"issued": 3, "text": "...a quoted result!"},
                ],
            },
            2,
        )

    assert check()["supported"] and check()["followed"] and not check()["first"]
    assert not check(issued=1)["supported"]
    assert not check(quote="quoted")["supported"]
    assert check(move=True)["move"] is None


def test_freeze_and_audit(tmp_path, monkeypatch):
    monkeypatch.setattr(
        trial, "inputs", lambda: {c: (VIEW, ["example"] * 7) for c in trial.CASES}
    )

    def fake(folder, prompt, shape, replies=None, *, fixed_read=False):
        if fixed_read:
            assert replies is None
            return {"result": PICK}
        assert (tmp_path / "design.json").exists()
        return {
            "result": {
                "move": 1,
                "issued": 1,
                "quote": "example example",
                "reason": "why",
            },
            "reads": [{"issued": 1, "text": "example example"}],
        }

    monkeypatch.setattr(trial, "call", fake)
    rows = trial.execute(tmp_path)
    assert len(rows) == 16
    assert trial.frozen_moves(tmp_path) == {c: [0, 1] for c in trial.CASES}
    monkeypatch.setattr(
        trial, "call", lambda *a, **kw: pytest.fail("cannot pay to audit")
    )
    monkeypatch.setattr(trial, "verify_session", fake)
    assert trial.execute(tmp_path, audit=True) == rows
    (tmp_path / "actions.json").write_text("[]")
    with pytest.raises(ValueError):
        trial.frozen_moves(tmp_path)
    with pytest.raises(ValueError):
        trial.execute(tmp_path, audit=True)
