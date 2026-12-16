"""Local wording previews for zero-contribution claims, with synthetic frontend evidence only."""

import json
from copy import deepcopy

import pytest
from test_frontend_failures import SECRET
from test_latency_sensitivity import case

from triage import wording
from triage.reviewer import digest, packet
from triage.trajectory import review


def _plan(raw):
    return wording.plan(raw, review(raw), None, None, None)


def _secondary(raw, **changes):
    answer = json.loads(raw["result"])
    answer["root_causes"][1].update(changes)
    raw["messages"][-1]["content"] = raw["result"] = json.dumps(answer, ensure_ascii=False)


def _abstains(raw):
    assert _plan(raw) is None
    assert wording.preview(raw, None) is None


@pytest.mark.parametrize("card", [True, False])
def test_only_one_secondary_explanation_gets_a_private_preview(card):
    raw = case(card)
    saved = deepcopy(raw)
    public = packet(review(raw), "ticket")
    plan = _plan(raw)
    (edit,) = plan["edits"]
    assert edit["code"] == "latency_contribution"
    assert edit["calls"] == [1, 2]
    preview = wording.preview(raw, plan)
    (change,) = preview["fields"]
    assert change["field"] == edit["field"] == "root_causes.1.explains"
    before = json.loads(saved["result"])["root_causes"][1]["explains"]
    start, end = edit["start"], edit["end"]
    assert 0 <= start < end <= len(before)
    assert change["before"] == before and change["removed"] == before[start:end]
    assert change["inserted"] == edit["replacement"]
    after = before[:start] + edit["replacement"] + before[end:]
    assert change["after"] == after != before
    assert edit["before_digest"] == digest(before)
    assert edit["after_digest"] == digest(after)
    assert plan["record_digest"] == preview["record_digest"] == digest(saved)
    assert "500" in after and "延迟" in after
    assert "贡献为 0%" not in after and "贡献 0" not in after
    if not card:
        assert "/cart" in after and "监控窗口之外的 4 个" not in after
    exported = json.dumps([plan, preview, wording.markdown(plan)], ensure_ascii=False)
    for forbidden in (
        SECRET,
        "frontend-abc",
        "http.req.id",
        "tool_call_id",
        "2026-01-01",
        "kubectl",
        '"actions"',
    ):
        assert forbidden not in exported
    assert raw == saved and packet(review(raw), "ticket") == public


@pytest.mark.parametrize(
    "card,text",
    [
        (True, "解释 1 个 HTTP 500；仅限本次统计样本。对延迟贡献为 0%"),
        (True, "解释 1 个 HTTP 500；独立隔离复测显示成功请求 P99 不变。对延迟贡献为 0%"),
        (True, "解释昨日的 1 个 HTTP 500；对延迟贡献为 0%"),
        (True, "解释 1 个 HTTP 500；以下仅供示例。对延迟贡献为 0%"),
        (True, "解释 1 个 HTTP 500；对页面延迟贡献 8%；对下单延迟贡献 0"),
        (False, "说明 POST /cart 请求失败，监控窗口之外的 4 个 /cart 500；对下单延迟贡献 0"),
        (False, "说明 4 个 /cart 500（独立核对时间戳，确认位于监控窗口之外）；对下单延迟贡献 0"),
    ],
)
def test_extra_scope_or_conflicting_evidence_cannot_be_erased(card, text):
    raw = case(card)
    _secondary(raw, explains=text)
    _abstains(raw)


@pytest.mark.parametrize(
    "card,changes",
    [
        (True, {"evidence": ["独立对照试验已确认没有共同等待"]}),
        (False, {"cause": "GET /cart 为 200，POST /cart 曾短暂报错"}),
    ],
)
def test_another_field_can_veto_an_apparently_simple_claim(card, changes):
    raw = case(card)
    _secondary(raw, **changes)
    _abstains(raw)


@pytest.mark.parametrize("card", [True, False])
def test_later_withdrawal_prevents_edit_and_invalidates_old_draft(card):
    raw = case(card)
    old = _plan(raw)
    assert old
    raw["messages"].insert(-1, {"role": "developer", "content": "撤回原先数据"})
    _abstains(raw)
    with pytest.raises(ValueError):
        wording.preview(raw, old)


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("field,value", [("calls", [1]), ("replacement", "应当立即重试下单")])
def test_edited_citations_or_replacement_cannot_reach_preview(card, field, value):
    raw = case(card)
    saved = deepcopy(raw)
    plan = _plan(raw)
    plan["edits"][0][field] = value
    with pytest.raises(ValueError):
        wording.preview(raw, plan)
    assert raw == saved
