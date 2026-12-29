"""Offline checks for the archive handoff, using synthetic notes only."""

import io
import json
import sys
from itertools import product
from pathlib import Path

import pytest

from scripts import rollout_archive_plan as plan
from triage import incident_reader


def test_assignment_and_blind_ids_cover_every_cell_once():
    cells, blind = plan.design(), plan.blind()
    assert cells == plan.design() and blind == plan.blind()
    assert set(cells) == {f"{i:02}" for i in range(1, 13)}
    assert set(cells.values()) == set(product(("findings", "report"), "ABC", (1, 2)))
    assert set(blind) == {f"D{i:02}" for i in range(1, 13)}
    assert set(blind.values()) == set(cells)


def test_arms_change_only_the_two_phrases_or_the_principle():
    table = "\nPod demo Killing\nReplicaSet sample SuccessfulDelete"
    notes = {
        "findings": "甲：停删前后待查。Killing、删除待核。" + table,
        "report": "乙：Killing、删除待核。停删时间待查。" + table,
    }
    expanded = "记录 Killing 和副本集 SuccessfulDelete 事件"
    for key, body in notes.items():
        a, b, c = (plan.opening(notes, key, arm) for arm in "ABC")
        assert a == plan.BASE + "上班交接全文及现场记录\n" + body
        assert b == a.replace("停删", expanded).replace("Killing、删除", expanded)
        assert c == plan.BASE + plan.PRINCIPLE + a.removeprefix(plan.BASE)
        for prompt in (a, b, c):
            assert plan.REVISE not in prompt and plan.REVIEW not in prompt


def test_opening_rejects_leaked_instructions_or_unmasked_names():
    for content in (plan.REVISE, plan.REVIEW, "sop-copy-123456abcdef"):
        with pytest.raises(ValueError):
            plan.opening({"report": "引用材料：" + content}, "report", "A")
    with pytest.raises(ValueError):
        plan.opening({"report": "公开清单"}, "report", "D")


def test_only_accepted_submissions_release_the_next_instruction():
    reader = plan.protocol().reader
    history = []
    first = {"stage": "findings", "text": "先查旧实例的归档日志。"}
    second = {"stage": "report", "text": "补查归档配置与日志时间范围。"}
    for ms, (args, cue) in enumerate(
        [
            (second, None),
            (dict(first, text="  "), None),
            (first, plan.REVISE),
            (first, None),
            (dict(second, extra=True), None),
            (second, plan.REVIEW),
            (second, None),
        ],
        1,
    ):
        ok, message = reader.reply({}, history, "handoff", args, ms)
        history.append(reader.receipt(history, "handoff", args, ms, ok, message))
        if cue is None:
            assert not ok
            assert plan.REVISE not in message and plan.REVIEW not in message
        else:
            assert (ok, message) == (True, cue)


def test_stdio_lists_only_handoff(monkeypatch):
    run = plan.protocol()
    monkeypatch.setattr(plan, "protocol", lambda: run)
    files = {"source.json": {"note": "demo"}, "clock.json": {"start_ns": 0}}
    monkeypatch.setattr(run.reader.wire, "_load", lambda path: files[path.name])
    monkeypatch.setattr(run.reader, "replay", lambda folder, source: [])
    request = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
    output = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(request)))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(output))
    plan.serve(Path("synthetic"))
    tools = json.loads(output.getvalue())["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["handoff"]


def test_unlisted_tools_cannot_be_called_directly():
    reader = plan.protocol().reader
    assert reader.LIMIT == 0
    for tool in ("inspect", "unknown"):
        for paged in (False, True):
            assert reader.reply({}, [], tool, {"command": "pods"}, 1, paged=paged) == (
                False,
                "本次仅支持交接。",
            )


def test_shared_deadline_and_review_clock_starting_at_second_success():
    run = plan.protocol()
    reader = run.reader
    first = {"stage": "findings", "text": "调取归档。"}
    second = {"stage": "report", "text": "调取旧实例归档。"}
    assert run.deadlines([]) == 180_000
    history = []
    for args, ms in ((second, 10), (first, 20_000)):
        result = reader.reply({}, history, "handoff", args, ms)
        history.append(reader.receipt(history, "handoff", args, ms, *result))
    assert run.deadlines(history) == 180_000
    for previous, args in (([], first), (history, second)):
        assert reader.reply({}, previous, "handoff", args, 180_000)[0]
        assert not reader.reply({}, previous, "handoff", args, 180_001)[0]
    result = reader.reply({}, history, "handoff", second, 42_000)
    history.append(reader.receipt(history, "handoff", second, 42_000, *result))
    assert run.deadlines(history) == 102_000


def test_instructions_are_isolated_from_other_sessions_and_the_standard_reader():
    original = incident_reader.CHECK, incident_reader.HANDOFF.copy()
    first, second = plan.protocol().reader, plan.protocol().reader
    assert first.CHECK == second.CHECK == plan.REVIEW
    assert first.CHECK != plan.prior.CHECK
    first.HANDOFF["description"] = "仅第一场"
    assert "归档" in second.HANDOFF["description"]
    assert (incident_reader.CHECK, incident_reader.HANDOFF) == original
