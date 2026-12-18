"""Control edits operate only in memory and preserve valid parallel batches."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page, _raw
from test_decision_scope import _scenario
from test_log_funnel import POD

from scripts import drift_log_scope as audit


def _case(why="日志无错误", fenced=False):
    first = _page("private-row", omitted=4)
    second = _page("private-peer")
    raw = _raw(first, second)
    for call in raw["tool_calls"]:
        call["result"]["data"] = "\n" + call["result"]["data"]
    h, r = _scenario(True, first, second)
    user, batch, a, peer, b = h
    batch["tool_calls"] += peer["tool_calls"]
    for i, req in enumerate(batch["tool_calls"]):
        req["index"] = i
    r["not_causes"] = [{"object": "frontend", "why": why}]
    ticks = chr(96) * 3
    body = json.dumps(r, ensure_ascii=False)
    if fenced:
        body = f"Summary\n{ticks}json\n{body}\n{ticks}\n"
    return [user, batch, b, a, {"role": "assistant", "content": body}], list(reversed(raw["tool_calls"]))


@pytest.mark.parametrize("fenced", [True, False])
def test_parallel_identity_and_well_formed_counterfactuals(fenced):
    h, a = _case(fenced=fenced)
    original = deepcopy((h, a))
    c, view = audit.audit(h, a)
    assert (h, a) == original
    assert c["controls"] == 2 and c["matched_pages"] == c["different_slot"] == 1
    (note,) = view["current"]
    page = note["pages"][0]
    assert page["archive"] == 2 and page["issued"] == 1
    assert page["visible_from"] == view["turn"] == 2
    assert not any(s in json.dumps(view, ensure_ascii=False) for s in (POD, "private", "日志无错误"))
    left = audit._without(h[:-1], note["pages"])
    (kept,) = left[1]["tool_calls"]
    assert kept["index"] == 0 and kept["id"] == left[-1]["tool_call_id"]
    variant = audit._limited(h[-1], note["field"], note["span"])
    assert ("Summary" in variant["content"]) == fenced
    assert "未展示部分" in variant["content"]


def test_multi_part_old_warning_not_treated_as_a_verified_single_claim():
    h, a = _case("日志无错误、无 500")
    c, view = audit.audit(h, a)
    assert not view["current"] and c["legacy_pages"] == 1
    assert view["baseline"]["not_causes.0.why"]["also_denies_500"]
    assert not c["controls"]


def test_swapped_archive_cannot_supply_a_different_receipt():
    h, a = _case()
    a[1]["result"]["data"] = a[0]["result"]["data"]
    with pytest.raises(ValueError):
        audit.audit(h, a)


def test_exclusion_checks_stay_out_of_first_actions_and_keep_other_questions(monkeypatch):
    from scripts import decision_drift as cli
    from triage import decision_log_scope

    h, _ = _case()
    locate = audit.decision_drift
    original = deepcopy(h)
    initial = locate.pending(h[:2], compacted=False)
    assert initial and "exclusion_log_checks" not in initial
    assert locate.pending(h, compacted=True) is None
    other = {"kind": "existing", "turn": 2}
    monkeypatch.setattr(locate.decision_terminal, "review", lambda *_: other)
    step = locate.pending(h, compacted=False)
    report = locate.locate(h, compacted=False)
    cli._check_steps(h, report)
    assert step["terminal"] == report["terminal"] == other
    assert report["exclusion_log_checks"] == step["exclusion_log_checks"]
    assert not locate.earliest(report) and not locate.actions(step)
    text = decision_log_scope.describe(step["exclusion_log_checks"][0])
    assert "第 2 轮" in text and "not_causes.0.why 第 1 至 5 个字符" in text
    assert "#1" in text and "可展示 5 行，显示了 1 行" in text and "未知" in text
    assert POD not in text and "private" not in text
    assert h == original
    monkeypatch.setattr(decision_log_scope, "review", lambda *_: [])
    report.pop("exclusion_log_checks")
    assert locate.locate(h, compacted=False) == report


def test_paired_error_description_identifies_both_rows_without_private_text():
    from triage import decision_log_scope

    h, r = _scenario(True)
    r["not_causes"] = [{"object": "frontend", "why": "日志没有 500"}]
    p = {"role": "assistant", "content": json.dumps(r, ensure_ascii=False)}
    (note,) = audit.decision_drift.pending([*h, p], compacted=False)["exclusion_log_checks"]
    text = decision_log_scope.describe(note)
    assert "第 1 行报错" in text and "第 2 行返回 500" in text
    assert "根因" in text and "private" not in text
