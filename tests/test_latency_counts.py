"""Detailed percentage and time claims. Use only synthetic requests and synthetic answers."""

import json
from copy import deepcopy

import pytest
from test_latency_sensitivity import case

from triage import failure_timing, frontend_failures, symptom_scope, wording
from triage.trajectory import review

CARD = "说明用户侧 30 个请求中有 1 个 HTTP 500（3.3%）和 8 笔下单中有 1 笔失败（12.5%）；对延迟贡献为 0%"
CART = (
    "解释 00:00:00 的 4 个 /cart 500（占全部请求 5.00%，且在用户 150 秒监控窗口之外）；对下单 220 ms 延迟贡献 0"
)


def source(text, card=True, **changes):
    raw = case(card)
    result = json.loads(raw["result"])
    result["root_causes"][1].update(explains=text, **changes)
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(result, ensure_ascii=False)
    return raw


def note(raw):
    trace = review(raw)
    failures = frontend_failures.evidence(raw, trace["events"])
    return failure_timing.inspect(raw, trace, symptom_scope.inspect(raw, trace, failures))


def preview(raw):
    old = deepcopy(raw)
    draft = wording.plan(raw, review(raw), None, None, None)
    assert raw == old
    if not draft:
        return None
    (change,) = wording.preview(raw, draft)["fields"]
    return draft["edits"][0], change, wording.markdown(draft)


@pytest.mark.parametrize("rates", [("3.3", "12.5"), ("3.33", "12.50"), ("3.333", "12.500")])
def test_retain_only_independently_checked_proportions_without_claiming_membership(rates):
    text = CARD.replace("3.3%", rates[0] + "%").replace("12.5%", rates[1] + "%")
    edit, change, md = preview(source(text))
    assert edit["basis"] == "conditional_card" and edit["field"] == "root_causes.1.explains"
    assert edit["visible_from"] == 3 and edit["calls"] == [1, 2]
    assert change["before"] == text
    assert edit["start"] == 0 and edit["end"] == len(text)
    for fact in ("30 个请求", "8 笔下单", *(p + "%" for p in rates), "290 毫秒", "是否计入", "无法量化"):
        assert fact in change["after"] and fact in md
    assert "下单延迟" not in change["after"]
    assert "主因" not in change["after"]


def test_only_unverified_denominator_window_and_contribution_removed():
    edit, change, md = preview(source(CART, False))
    assert edit["basis"] == "outside_count" and edit["calls"] == [1, 2]
    assert edit["start"] == CART.index("（")
    assert change["after"].startswith(CART[: CART.index("（")] + "。")
    assert "仅凭这些记录" in change["after"] and "下单延迟" in change["after"]
    assert "5.00%" not in change["after"] and "220 ms" not in change["after"]
    assert "00:00:00" not in json.dumps(edit, ensure_ascii=False) + md
    assert "“。" not in md and "保留前文" in md


@pytest.mark.parametrize(
    "bad",
    [
        CARD.replace("30 个", "31 个"),
        CARD.replace("8 笔", "9 笔"),
        CARD.replace("3.3%", "3.2%"),
        CARD.replace("12.5%", "12.49%"),
        CARD.replace("3.3%", "0%"),
        CARD.replace("12.5%", "100%"),
        CARD.replace("有 1 个", "有 2 个"),
        CARD.replace("贡献为 0%", "贡献为 0.001%"),
        CARD.replace("；", "，另有独立对照；"),
        "示例" + CARD,
        CARD + "，需要重查",
        CARD + "。对延迟贡献为 0%",
        CARD.replace("；", "；\n"),
    ],
)
def test_does_not_drop_evidence_or_repair_unverified_rates(bad):
    raw = source(bad)
    assert preview(raw) is None
    observed = note(raw)
    assert not observed or not observed["draft"]


@pytest.mark.parametrize(
    "bad",
    [
        CART.replace("00:00", "24:30"),
        CART.replace("00:00", "12:60"),
        CART.replace("4 个", "8 个"),
        CART.replace("150 秒", "120 秒"),
        CART.replace("5.00%", "101.00%"),
        CART.replace("占全部", "经过独立采样，占全部"),
        CART.replace("解释", "解释了昨日"),
        CART.replace("；", "；对浏览耗时贡献 10%。"),
        CART.replace("之外", "之内"),
        CART + "（通过隔离实验核实）",
        CART.replace("之外", "之外，时钟已核对"),
    ],
)
def test_unsupported_timestamp_or_second_assertion_stays_out_of_edits(bad):
    raw = source(bad, False)
    assert preview(raw) is None
    observed = note(raw)
    assert not observed or not observed["draft"]


@pytest.mark.parametrize(
    "parts",
    [
        {"evidence": [{"claim": "已独立校验，贡献为零"}]},
        {"alternatives": ["可能令其余请求额外等待 100ms"]},
        {"cause": "已核对 POST /cart 时间"},
        {"cause": "只有POST /cart 请求失败"},
    ],
)
def test_context_outside_the_field_can_veto_a_suggestion(parts):
    raw = source(CART, False, **parts)
    assert not preview(raw)
    observed = note(raw)
    assert not observed or not observed["draft"]


def test_untrusted_prologue_and_changed_body_are_not_accepted():
    raw = source(CARD)
    pinned = wording.plan(raw, review(raw), None, None, None)
    assert pinned and not wording.plan(raw, review(raw), None, None, None, route_conflict=True)
    raw["result"] = raw["messages"][-1]["content"] = (
        "前一版已撤回\n" + chr(96) * 3 + "json\n" + raw["result"] + "\n" + chr(96) * 3
    )
    assert preview(raw) is None
    with pytest.raises(ValueError):
        wording.preview(raw, pinned)


def test_never_stack_two_edits_of_the_same_text(monkeypatch):
    raw = source(CARD)
    original = wording.plan(raw, review(raw), None, None, None)
    monkeypatch.setattr(wording.series_edit, "propose", lambda *_: [original["edits"][0]])
    assert wording.plan(raw, review(raw), {"other": True}, None, None) is None
