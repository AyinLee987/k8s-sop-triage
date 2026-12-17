"""A current clock-qualified summary can support wording without a historical removal estimate."""

import json
from copy import deepcopy

import pytest
from test_claim_focus_guards import _answer
from test_trajectory_draft import load, prepare_one

from experiments.business import refusal_scope_trial as study
from scripts import review_pairs, scope_sensitivity
from triage import (
    claim_focus,
    latency_edit,
    latency_sensitivity,
    symptom_scope,
    wording,
)

COUNTS = "说明用户侧 4 个请求中有 1 个 HTTP 500（25%）和 4 笔下单中有 1 笔失败（25%）；对延迟贡献为 0%"


def _raw(rejected=244, *, counts=False):
    raw = study.transcript({"rejected_ms": rejected, "ok_ms": [245, 246, 247]}, template="current")
    if counts:
        report = json.loads(raw["result"])
        report["root_causes"][1]["explains"] = COUNTS
        _answer(raw, report)
    return raw


def _plan(raw, **kwargs):
    return wording.plan(raw, wording.review(raw), None, None, None, **kwargs)


@pytest.mark.parametrize("rejected", [244, 246, 265])
@pytest.mark.parametrize("counts", [True, False])
def test_qualify_the_zero_without_inventing_a_removal_result_or_moving_a_claim(rejected, counts):
    raw = _raw(rejected, counts=counts)
    before = deepcopy(raw)
    plan = _plan(raw)
    (edit,) = plan["edits"]
    assert edit["basis"] == "current_card" and edit["calls"] == [1, 2]
    text = wording.markdown(plan)
    assert "拒卡与摘要是否逐笔对应" in text and "摘要中没有 5xx" not in text
    preview = wording.preview(raw, plan)
    (change,) = preview["fields"]
    updated = change["after"]
    assert "贡献为 0" not in updated and "是否计入该批样本仍需逐笔核对" in updated
    if counts:
        assert updated.count("25%") == 2 and f"耗时 {rejected} 毫秒" in updated and "对延迟的影响" in updated
    else:
        assert "解释 1 个 HTTP 500。" in updated and "对下单延迟的影响" in updated
    trace = wording.review(raw)
    events = latency_edit.evidence(raw, trace["events"])
    timing = latency_edit.failure_timing.inspect(raw, trace, symptom_scope.inspect(raw, trace, events))
    assert timing["draft"] and not latency_sensitivity.inspect(raw, timing)
    assert latency_edit.assess(raw, trace, wording.parse_report(raw)) is None
    assert claim_focus.project(raw)["state"] == "unchanged"
    assert review_pairs._scope_view(raw, preview) is None
    assert scope_sensitivity.select(raw)["trial"] == []
    assert raw == before


@pytest.mark.parametrize(
    ("original", "damaged"),
    [
        ("按请求编号核对", "缺少请求编号，按条数估算"),
        ("100.0%", "99.9%"),
        ("共 1 次。", "共 2 次。"),
        ("99 分位 247 毫秒", "99 分位 146 毫秒"),
        ("轮询累计等待 15 秒，", "最近 15 秒"),
        ("下单请求耗时中位数 245.5 毫秒。", ""),
        ("下单 4 次", "下单 5 次"),
        ("按请求编号核对", ""),
    ],
)
def test_no_unverified_or_other_template_counts(original, damaged):
    raw = _raw()
    initial = raw["messages"][0]
    assert original in initial["content"]
    initial["content"] = initial["content"].replace(original, damaged)
    assert _plan(raw) is None


@pytest.mark.parametrize(
    "case",
    [
        "receipt",
        "missing_data",
        "wrong_target",
        "effect",
        "retract",
        "rate",
        "conflict",
        "repeated",
        "record_only",
    ],
)
def test_changed_evidence_or_claim_is_not_covered_by_the_timing_note(case):
    raw = _raw(counts=True)
    report = json.loads(raw["result"])
    if case == "receipt":
        raw["tool_calls"][0]["result"]["data"] += " changed"
    elif case == "missing_data":
        del raw["tool_calls"][1]["result"]["data"]
    elif case == "wrong_target":
        report["root_causes"][1]["object"] = "shippingservice"
    elif case == "effect":
        report["explanation"] = "复测确认 paymentservice 导致额外延迟 120 毫秒。"
    elif case == "retract":
        raw["messages"][0]["content"] += "\n之前的摘要已撤回。"
    elif case == "rate":
        report["root_causes"][1]["explains"] = COUNTS.replace("25%", "26%")
    elif case == "conflict":
        raw["prompt"] = "不同的告警和监控摘要"
    elif case == "repeated":
        raw["messages"].insert(1, deepcopy(raw["messages"][0]))
    else:
        raw["record_only"] = True
    _answer(raw, report)
    assert _plan(raw) is None


def test_local_sheet_keeps_both_root_objects_and_separate_scope_arm(tmp_path):
    raw = _raw()
    assert _plan(raw, route_conflict=True) is None
    src, batch, spec = prepare_one(tmp_path, raw)
    assert load(spec)["edits"][0]["basis"] == "current_card"
    sheet = tmp_path / "sheet"
    review_pairs.prepare(batch, sheet, source=src, wording=True, scope_trial=True)
    data = load(sheet / "private.json")
    (row,) = data["runs"].values()
    assert row["arms"]["scope_trial"]["code"] == row["original"]
    assert row["arms"]["wording"]["code"] != row["original"]
    for view in load(sheet / "reports.json")["answers"].values():
        assert [x["object"] for x in view["report"]["root_causes"]] == ["checkoutservice", "paymentservice"]
