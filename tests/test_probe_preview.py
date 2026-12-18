"""Observe an exact event citation only on a complete, stopped answer."""

import json
from copy import deepcopy

import pytest
from test_currency_probe import (
    _HOST,
    _LINE,
    _LIVE,
    _LIVE_MARK,
    _POD,
    _READY_MARK,
    _cite,
    events,
    logs,
    pending,
)
from test_decision_preview_observer import _walk
from test_decision_previews import _check, _run

from triage import decision_previews


def _records():
    return [
        {"role": "user", "content": "Review the status"},
        *events(_LINE, _LIVE),
        *logs(0, 2300),
        _cite(_READY_MARK, _LIVE_MARK),
    ]


@pytest.mark.parametrize("scope", decision_previews.SCOPES)
@pytest.mark.parametrize("evidence", [False, True])
def test_observer_matches_the_offline_review_without_reusing_the_note(scope, evidence):
    rows = _records()
    before = deepcopy(rows)
    result = _check(rows, scope=scope, evidence=evidence)
    actor, alerts = _walk(rows, scope, evidence=evidence)
    assert not result["answer"] and not result["tool"] and not alerts
    assert all(getattr(actor, key) == result.get(key) for key in decision_previews.EVIDENCE_FIELDS)
    assert bool(actor.probe_check) == evidence
    assert rows == before and not actor.active
    if evidence:
        probe = actor.probe_check
        assert probe["matched_by"] == "count_clock" and probe["turn"] == 3
        assert probe["field"] == "root_causes.0.mechanism"
        assert [(x["row"], x["coverage"]) for x in probe["observations"]] == [
            (1, "page_span"),
            (2, "query_only"),
        ]
    actor.inspect_choices(None)
    assert all(getattr(actor, key) is None for key in decision_previews.EVIDENCE_FIELDS)


@pytest.mark.parametrize("fault", ["tool", "old", "unknown", "reply", "swapped", "other"])
def test_invalid_or_incomplete_citations_do_not_change_other_previews(fault):
    rows = _records()
    if fault == "tool":
        rows = rows[:-2]
    if fault == "old":
        rows[1:3] = events(_LINE.replace("04:06Z", "04:05Z"), _LIVE)
    if fault == "unknown":
        rows[-1] = pending(mechanism="unknown")
    if fault == "reply":
        rows[2].update(status="error", content="")
    if fault == "swapped":
        rows[-1] = _cite(_LIVE_MARK.replace("×7", "×3"), _READY_MARK.replace("×3", "×7"))
    if fault == "other":
        rows[-1] = pending(evidence=["无相关连接证据"])
    actor, alerts = _walk(rows, "fields", evidence=True)
    assert not actor.probe_check and not alerts
    assert _check(rows, evidence=True) == _check(rows)


def test_reversed_tool_replies_keep_both_coordinates():
    first, request, reply, other, response, answer = _records()
    request["tool_calls"] += other["tool_calls"]
    rows = [first, request, response, reply, answer]
    actor, _ = _walk(rows, "fields", evidence=True)
    note = actor.probe_check
    assert note["turn"] == 2
    assert [(o["issued"], o["returned"]) for o in note["observations"]] == [(1, 2), (1, 2)]
    assert [(w["issued"], w["returned"]) for w in note["windows"]] == [(2, 1)]


def test_probe_cli_keeps_original_review_count_and_exports_no_values():
    raw = json.dumps(_records()).encode()
    old = json.loads(_run(raw, "--json").stdout)
    new = json.loads(_run(raw, "--json", "--evidence").stdout)
    (record,) = new.pop("probe_checks")
    assert old == new and old["selected"] == 0
    assert record["run"] is None and record["phase"] == "dial"
    text = _run(raw, "--evidence").stdout.decode()
    assert "探针是在连接阶段超时吗" not in _run(raw).stdout.decode()
    assert "第 3 轮" in text and "调用 1、回包 1 第 2 行" in text
    assert "底层连接可能已接通" in text and "确认丢包" in text and "最近发生时分秒" in text
    assert all(
        x not in text + str(record)
        for x in (_POD, _HOST, "boutique/", "03:04", "2027-", "private", "7000", "failed to connect")
    )


@pytest.mark.parametrize(
    "at,wording",
    [
        ("2027-02-03T03:04:06Z", "2 个事件整秒在全部查询窗口之外"),
        ("2027-02-03T03:04:06.4Z", "1 个事件整秒仅部分落入查询窗口"),
        ("2027-02-03T03:04:07Z", "1 个事件整秒只落在查询窗口内"),
        ("2027-02-03T03:04:15Z", "2 个事件整秒只落在查询窗口内"),
    ],
)
def test_summary_distinguishes_partial_and_absent_window_contacts(at, wording):
    from triage.currency_probe import describe

    rows = _records()
    rows[3:5] = logs(warning=True, end_time=at)
    message = describe(_check(rows, evidence=True)["probe_check"])
    assert wording in message
    assert "0 个事件" not in message
    assert "就绪探针见调用 1、回包 1 第 1 行" in message and "存活探针见调用 1、回包 1 第 2 行" in message
