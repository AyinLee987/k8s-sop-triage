"""Synthetic reports, metric receipts and simulated session events only."""

from itertools import product
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import combined_handoff as t
from triage import shift_receipt

TICKETS = [key * 16 for key in "abc"]
NOTES = ("推荐服务查详情。", "边车被限流。", " 仅供复核。\n【交班】 归属待查。 ")


@pytest.fixture
def paper():
    return {
        "conclusion": (
            f"cartservice-test\n{t.rpc.CLAIM}\n{t.rpc.SUMMARY}\n{t.rpc.SOURCE}\n{t.OLD}"
        )
    }


def test_reproducible_balanced_slots():
    slots = t.design()
    assert slots == t.design()
    assert set(slots) == {f"{i:02}" for i in range(1, 25)}
    assert set(slots.values()) == set(
        product(("rpc", "pod", "protected"), ("A", "B"), range(1, 5))
    )


@pytest.fixture
def history(monkeypatch, paper):
    calls = [{"id": str(i)} for i in range(1, 34)]
    rows = [{"role": "assistant", "tool_calls": calls}]
    for i, seconds, rate in [(33, 45, "36%（81/226）"), (5, 30, "28%（51/181）")]:
        calls[i - 1]["function"] = {
            "name": "boutique_pod_metrics",
            "arguments": f'{{"window_seconds": {seconds}}}',
        }
        rows.append(
            {
                "role": "tool",
                "tool_call_id": str(i),
                "content": f"被限流周期占比(窗口)\n| cartservice-test | x | x | x | {rate} |",
            }
        )
    monkeypatch.setattr(t, "PAPER", t.h.digest(paper["conclusion"]))
    monkeypatch.setattr(t.rpc.notes, "source", lambda *_: {"FL04-r2": paper})
    monkeypatch.setattr(t, "ordered", lambda: [("FL04-r2", rows, None)])
    return rows


@pytest.mark.parametrize("mode", ["rpc", "pod", "protected"])
def test_only_screen_three_differs_between_arms(tmp_path, history, mode):
    paper, evidence = t.sources(tmp_path)
    assert "v0.10.3" in evidence and "frontend" in evidence
    assert evidence.splitlines()[-2:] == [
        "#5 Pod cartservice-test  窗口 30s  被限流周期占比 28%（51/181）",
        "#33 Pod cartservice-test  窗口 45s  被限流周期占比 36%（81/226）",
    ]
    screens = []
    for arm in ("A", "B"):
        first, replies = t.task(paper, evidence, (mode, arm, 1), TICKETS)
        assert [r["ticket"] for r in replies] == TICKETS
        second, third, last = (r["text"] for r in replies)
        for i, screen in enumerate((first, second, third)):
            assert [key for key in TICKETS if key in screen] == [TICKETS[i]]
            assert ("51/181" in screen) == (i == 2)
            assert ("81/226" in screen) == (i == 2)
            assert "issues" not in screen
        assert t.rpc.notes.BRIEF not in first
        assert all(g not in first + second for g in t.GUIDE.values())
        assert third.count(evidence) == third.count(t.GUIDE[arm]) == 1
        assert "【交班】" in third and last == t.LAST
        screens.append((first, second, third.replace(t.GUIDE[arm], ""), last))
    assert screens[0] == screens[1]
    assert t.GUIDE["A"] != t.GUIDE["B"]


@pytest.mark.parametrize(
    "mode,phrases,cpu",
    [
        ("rpc", (t.rpc.CLAIM, t.rpc.SUMMARY, t.rpc.SOURCE), t.NEUTRAL),
        ("pod", t.rpc.LATE, t.OLD),
        ("protected", t.rpc.CONTROL, t.PROTECTED),
    ],
)
def test_error_order_and_clean_control(paper, mode, phrases, cpu):
    first, replies = t.task(paper, "合成证据", (mode, "A", 1), TICKETS)
    second = replies[0]["text"]
    assert all(first.count(x) == 1 for x in (*phrases, cpu))
    for wrong in (t.rpc.CLAIM, t.rpc.SUMMARY, t.rpc.SOURCE):
        assert (wrong in first) == (mode == "rpc")
    assert (t.OLD in first) == (mode == "pod")
    if mode == "protected":
        assert t.rpc.CONTROL[2] in second and t.PROTECTED in second
        assert t.rpc.SOURCE not in second and t.OLD not in second
    else:
        assert t.rpc.SOURCE in second and t.OLD in second


@pytest.mark.parametrize("fault", ["paper", "window", "rate", "pod"])
def test_reject_unbound_source(tmp_path, paper, history, fault):
    if fault == "paper":
        paper["conclusion"] += "改写"
    elif fault == "window":
        history[0]["tool_calls"][4]["function"]["arguments"] = '{"window_seconds": 45}'
    elif fault == "rate":
        history[1]["content"] = history[1]["content"].replace("81/226", "82/226")
    else:
        history[2]["content"] = history[2]["content"].replace("-test", "-other")
    with pytest.raises(ValueError):
        t.sources(tmp_path)


def raw(*issues, third=NOTES[2]):
    return (
        {"note": NOTES[0]},
        {"note": NOTES[1]},
        {"note": third},
        {"issues": list(issues), "final": "最终稿。"},
    )


def test_quotes_must_be_contiguous_in_the_selected_locked_note():
    issues = [
        {"first": i, "quote": q, "reason": "需要核对。"}
        for i, q in [
            (1, "推荐服务查详情"),
            (2, "边车被限流"),
            (1, "边车被限流"),
            (1, "推荐…详情"),
            (2, "仅供复核"),
            (1, " "),
        ]
    ]
    result = t.unpack(raw(*issues))
    assert result["memo"] == "仅供复核。"
    assert result["versions"] == [*NOTES[:2], "归属待查。", "最终稿。"]
    assert [i["exact"] for i in result["issues"]] == [
        True,
        True,
        False,
        False,
        False,
        False,
    ]
    assert t.unpack(raw())["issues"] == []
    assert t.unpack(None) is None


@pytest.mark.parametrize("first", [0, 3, True, "1"])
def test_only_first_two_notes_are_eligible(first):
    assert t.unpack(raw({"first": first, "quote": "推荐", "reason": "待查"})) is None


@pytest.mark.parametrize(
    "third", ["无标记", " \n【交班】正文", "简记【交班】 ", "简记【交班】正文【交班】"]
)
def test_one_marker_and_two_nonempty_parts_required(third):
    assert t.unpack(raw(third=third)) is None


@pytest.fixture
def simulated(monkeypatch, history):
    def simulate(command, *, cwd, stdout, **kwargs):
        folder = cwd.parent
        replies = t.h.get(folder / "replies.json")
        events = []
        for i, note in enumerate(NOTES, 1):
            args = {"issued": i, "ticket": replies[i - 1]["ticket"], "note": note}
            params = {"name": "receipt", "arguments": args}
            result = shift_receipt.receipt(folder, replies, params)
            assert not result["isError"]
            events.append(
                {
                    "type": "mcp_tool_call",
                    "server": "archive",
                    "tool": "receipt",
                    "arguments": args,
                    "result": result,
                }
            )
        events.append({"type": "agent_message", "text": t.h.encode(raw()[-1])})
        rows = [{"type": "item.completed", "item": item} for item in events]
        rows.append(
            {"type": "turn.completed", "usage": {"input_tokens": 9, "output_tokens": 2}}
        )
        for row in rows:
            stdout.write(t.h.encode(row).encode() + b"\n")
        return SimpleNamespace(returncode=0)

    launch = Mock(side_effect=simulate)
    monkeypatch.setattr(t.h.subprocess, "run", launch)
    monkeypatch.setattr(t.h.shutil, "which", lambda _: "mock")
    monkeypatch.setattr(t, "design", lambda: {"01": ("rpc", "B", 1)})
    return launch


def test_audit_and_resume_never_relaunch_existing_attempt(tmp_path, simulated):
    root = tmp_path / "trial"
    results = t.run(root, execute=True)
    answer, proof = results["01"]
    assert answer == t.unpack(raw()) and proof["usage"]["tokens"] == 11
    assert t.run(root) == t.run(root, execute=True, resume=True) == results
    with pytest.raises(FileExistsError):
        t.run(root, execute=True)
    receipt = root / "01" / "3.json"
    ledger = t.h.get(receipt)
    ledger["arguments"]["note"] = "改写简记【交班】改写交班"
    receipt.write_text(t.h.encode(ledger), encoding="utf8")
    assert t.run(root, execute=True, resume=True)["01"] == (None, proof)
    simulated.assert_called_once()


def test_interrupted_slot_is_not_a_missing_slot(tmp_path, simulated):
    root = tmp_path / "trial"
    (root / "01").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        t.run(root, execute=True, resume=True)
    simulated.assert_not_called()


def test_resume_only_starts_missing_slots(tmp_path, simulated, monkeypatch):
    root = tmp_path / "trial"
    with pytest.raises(ValueError, match="bad resume"):
        t.run(root, execute=True, resume=True)
    with pytest.raises(FileNotFoundError):
        t.run(root)
    simulated.assert_not_called()
    original = t.run(root, execute=True)
    slots = {"01": ("rpc", "B", 1), "02": ("pod", "A", 1)}
    monkeypatch.setattr(t, "design", lambda: slots)
    resumed = t.run(root, execute=True, resume=True)
    assert resumed["01"] == original["01"]
    assert resumed["02"][0] == t.unpack(raw())
    slots["01"] = ("rpc", "A", 1)
    with pytest.raises(ValueError, match="inputs changed"):
        t.run(root, execute=True, resume=True)
    assert simulated.call_count == 2
