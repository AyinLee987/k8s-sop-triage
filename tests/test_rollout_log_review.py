"""Offline controls for the paired rollout-log review, using synthetic records only."""

from itertools import product

import pytest

from scripts import incident_run
from scripts import rollout_log_review as review
from triage import incident_reader

ARMS = ("ordinary", "scope")


@pytest.fixture
def source():
    return {
        "start": "2026-10-01T10:00:00Z",
        "cut": "2026-10-01T10:10:00Z",
        "resources": {
            "pods": [{"metadata": {"name": "new-pod", "uid": "new-uid"}}],
            "events": [
                {
                    "involvedObject": {
                        "kind": "Pod",
                        "name": "old-pod",
                        "uid": "old-uid",
                    },
                    "reason": "Killing",
                }
            ],
        },
    }


def test_design_pairs_each_source_once_and_repeats_the_assignment():
    cells = review.design()
    assert cells == review.design()
    assert set(cells) == {"01", "02", "03", "04"}
    assert set(cells.values()) == set(product(("136", "140"), ARMS))


def test_protocol_isolates_runner_reader_and_clocks():
    original_check = incident_reader.CHECK
    plain, scoped = (review.protocol(arm) for arm in ARMS)
    assert len({plain, scoped, incident_run}) == 3
    assert len({plain.reader, scoped.reader, incident_reader}) == 3
    assert plain.reader.CHECK == review.CHECK
    assert scoped.reader.CHECK == review.CHECK + review.SCOPE

    notes = [{"tool": "handoff", "ok": True, "ms": t} for t in (100, 500)]
    for run in (plain, scoped):
        assert run.reader.LIMIT == 8
        assert run.deadlines([]) == run.deadlines(notes[:1]) == 300_000
        assert run.deadlines(notes) == 120_500

    assert incident_run.reader is incident_reader
    assert incident_reader.CHECK == original_check
    assert incident_reader.LIMIT == 32
    assert incident_run.deadlines([]) == 720_000
    assert incident_run.deadlines(notes) == 180_500


@pytest.mark.parametrize("arm", ARMS)
def test_query_and_report_limits_leave_standard_tools_unchanged(arm, source):
    reader = review.protocol(arm).reader
    args = {"command": "pods"}
    history = [{"tool": "inspect", "ok": False}] * 7
    eighth = reader.reply(source, history, "inspect", args, 100, paged=True)
    assert eighth[0]
    assert eighth == incident_reader.reply(
        source, history, "inspect", args, 100, paged=True
    )
    history.append(reader.receipt(history, "inspect", args, 100, *eighth))
    assert reader.reply(source, history, "inspect", args, 101, paged=True) == (
        False,
        "已达 8 次查询上限。",
    )
    assert (
        incident_reader.reply(source, history, "inspect", args, 101, paged=True)
        == eighth
    )

    note = {"stage": "findings", "text": "记录已见事件。"}
    assert reader.reply(source, history, "handoff", note, 300_000)[0]
    assert not reader.reply(source, history, "handoff", note, 300_001)[0]
    assert incident_reader.reply(source, history, "handoff", note, 300_001)[0]


def test_opening_is_shared_without_advance_review_instructions(source):
    prompts = []
    for arm in ARMS:
        review.protocol(arm)
        prompts.append(review.opening(source))
    ordinary, scoped = prompts
    assert ordinary == scoped
    assert ordinary.count(review.SCOPE) == 1
    assert review.CHECK not in ordinary
    assert "回看" not in ordinary and "复核" not in ordinary
    assert "8 次查询" in ordinary and "5 分钟" in ordinary
    assert "old-uid" in ordinary and "new-uid" in ordinary and "Killing" in ordinary


def test_only_successful_final_receipt_releases_the_review_cue(source):
    findings = {"stage": "findings", "text": "旧实例出现终止事件。"}
    report = {"stage": "report", "text": "旧实例业务状态待核实。"}
    replies = {}
    for arm in ARMS:
        reader = review.protocol(arm).reader
        history = []
        replies[arm] = []
        for ms, args in enumerate((report, findings, report, report), 1):
            result = reader.reply(source, history, "handoff", args, ms, paged=True)
            history.append(reader.receipt(history, "handoff", args, ms, *result))
            replies[arm].append(result)
        assert [row["ok"] for row in history] == [False, True, True, False]

    ordinary, scoped = replies["ordinary"], replies["scope"]
    for i in (0, 1, 3):
        assert ordinary[i] == scoped[i]
        assert review.CHECK not in ordinary[i][1]
        assert review.SCOPE not in ordinary[i][1]
    assert ordinary[2] == (True, review.CHECK)
    assert scoped[2] == (True, review.CHECK + review.SCOPE)
