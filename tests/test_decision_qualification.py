"""Correcting unsupported precision is independent of structural root-cause decisions."""

import json
from copy import deepcopy

import pytest
from test_decision_scope import _scenario

from triage import decision_qualification as q
from triage import decision_scope, holmes_io


def _pending(report, frame):
    text = json.dumps(report, ensure_ascii=False)
    if frame:
        text = "\x60\x60\x60json\n" + text + "\n\x60\x60\x60"
    return {"role": "assistant", "content": text}


def _preview(history, pending, prompt):
    before = deepcopy((history, pending))
    proposal = q.preview(history, pending, prompt=prompt)
    assert before == (history, pending)
    assert all(
        k not in repr(proposal)
        for k in ("visa_electron", "private", "shippingservice", "request error", "答案")
    )
    return proposal


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("frame", [False, True])
@pytest.mark.parametrize("style", ["counts", "short", "checkout"])
def test_change_only_one_field_and_keep_order(card, frame, style):
    history, report = _scenario(card)
    report["not_causes"] = [{"object": "private"}]
    report["unexplained"] = ["private"]
    secondary = report["root_causes"][1]
    if style == "counts":
        secondary["explains"] = (
            "解释用户侧 30 个请求中的 1 个 HTTP 500（3.3%）与 8 笔下单中有 1 笔失败（12.5%）；对延迟贡献为 0"
            if card
            else "仅说明 14:01:00 的 4 个 /cart 500（在用户 150 秒监控窗口之外）；对延迟贡献为 0"
        )
    if style == "checkout":
        secondary["explains"] = secondary["explains"].split("；")[0] + "；对下单延迟贡献为 0"
    pending = _pending(report, frame)
    prompt = history[0]["content"]
    preview = _preview(history, pending, prompt)
    assert preview.summary["field"] == "root_causes.1.explains"
    assert preview.summary["issued"] == preview.summary["returned"] == 1
    assert preview.summary["turn"] == preview.summary["visible_from"] == 2
    restored = deepcopy(preview.report)
    new = restored["root_causes"][1]["explains"]
    assert "无法量化" in new and "贡献为 0" not in new and "监控窗口之外" not in new
    if style == "counts" and card:
        assert "3.3%" in new and "12.5%" in new
    if style == "counts" and not card:
        assert "14:01:00" in new and "4 个 /cart 500" in new
    if style == "checkout":
        assert "下单延迟" in new
    restored["root_causes"][1]["explains"] = secondary["explains"]
    assert holmes_io._same_json(restored, report)
    assert not _preview(history, _pending(preview.report, frame), prompt)
    preview.report["root_causes"].clear()
    assert _preview(history, pending, prompt).report["root_causes"]


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize(
    "mode",
    [
        "absent",
        "empty",
        "short",
        "other",
        "withdraw",
        "multi",
        "altered",
        "fragment",
        "fence_after",
        "fence_before",
        "unsigned",
        "signature",
        "secondary",
        "two",
        "uncertain",
    ],
)
def test_no_template_or_prompt_shortcuts(card, mode):
    history, report = _scenario(card)
    question = history[0]["content"]
    pending = _pending(report, True)
    if mode == "absent":
        question = None
    if mode == "empty":
        question = " "
    if mode == "short":
        question = question.splitlines()[0]
    if mode == "other":
        question += " different"
    if mode == "withdraw":
        question += "\n撤回上述资料"
        history[0]["content"] = question
    if mode == "multi":
        history.insert(1, deepcopy(history[0]))
    if mode == "altered":
        history[0]["content"] += "\nprivate"
    if mode == "fragment":
        history[0]["content"] = [{"type": "text", "text": s} for s in question.splitlines()]
    if mode == "fence_after":
        pending["content"] += "\n撤回"
    if mode == "fence_before":
        pending["content"] = "以下仅供示例\n" + pending["content"]
    if mode == "unsigned":
        pending["tool_calls"] = [{}]
    if mode == "signature":
        pending["thought_signature"] = "private"
    if mode == "two":
        report["root_causes"].append(deepcopy(report["root_causes"][1]))
        pending = _pending(report, True)
    if mode == "secondary":
        report["root_causes"][1]["role"] = "primary"
        pending = _pending(report, True)
    if mode == "uncertain":
        report["root_causes"][1]["explains"] += " 尚不确定"
        pending = _pending(report, True)
    assert _preview(history, pending, question) is None


@pytest.mark.parametrize(
    "n,p,k,qrate",
    [(29, "3.3", 8, "12.5"), (30, "3.4", 8, "12.5"), (30, "3.3", 7, "12.5"), (30, "3.3", 8, "12.6")],
)
def test_a_hint_does_not_validate_rates_or_grant_an_edit(n, p, k, qrate):
    history, report = _scenario(True)
    report["root_causes"][1]["explains"] = (
        f"解释用户侧 {n} 个请求中的 1 个 HTTP 500（{p}%）与 {k} 笔下单中有 1 笔失败（{qrate}%）；对延迟贡献为 0"
    )
    pending = _pending(report, False)
    assert decision_scope.review(history, pending)
    assert _preview(history, pending, history[0]["content"]) is None
