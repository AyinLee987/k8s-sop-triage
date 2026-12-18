"""Global statistical qualifications must not be rewritten into different causal claims."""

import pytest
from latency_qualification_replay import _LOCATIONS, _PLAIN, _SCOPED, _both
from test_decision_qualification import _pending
from test_decision_scope import _scenario
from test_latency_edit import _plan
from test_latency_sensitivity import case

from triage import decision_text, latency_context, wording


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("where", _LOCATIONS)
@pytest.mark.parametrize("text", (*_SCOPED, *_PLAIN))
def test_same_visible_report_different_locations(card, where, text):
    assert _both(card, where, text) == (("hint", "held") if text in _SCOPED else ("preview", "preview"))


@pytest.mark.parametrize(
    "text",
    [
        "本文的延迟贡献指剔除拒卡订单前后下单中位数的差值。两次均为 482 毫秒。",
        "拒卡的延迟贡献仅指这次记录。",
        "该数值仅指样本占比。",
        "P５０　在移　除一笔后没有变化。",
        "Excluding one record, the 99.5 percentile is identical.",
        "Latency contribution refers only to these records.",
    ],
)
def test_explicit_definition_or_comparison(text):
    assert latency_context.scoped_comparison(text)


@pytest.mark.parametrize("separator", ["。", "；", ". ", "\n", "！", "？"])
def test_operation_in_an_unrelated_sentence_does_not_hide_a_preview(separator):
    text = "P50 为 482 毫秒" + separator + "删除旧文件后再次排查"
    assert not latency_context.scoped_comparison(text)
    assert _both(True, "preface", text) == ("preview", "preview")


def test_no_combining_separate_fields_or_private_provider_reasoning():
    history, report = _scenario(True)
    report["root_causes"][0]["evidence"] = ["P50 为 482 毫秒", "删除旧文件"]
    pending = _pending(report, True)
    pending["reasoning_content"] = _SCOPED[0]
    assert decision_text.preview(history, pending, prompt=history[0]["content"])


@pytest.mark.parametrize("card", [True, False])
def test_previous_edit_no_longer_valid_after_qualification(card):
    raw = case(card)
    plan = _plan(raw)
    assert plan and wording.preview(raw, plan)
    new = _SCOPED[0] + "\n" + chr(96) * 3 + "json\n" + raw["result"] + "\n" + chr(96) * 3
    raw["messages"][-1]["content"] = raw["result"] = new
    assert _plan(raw) is None
    with pytest.raises(ValueError, match="draft does not match"):
        wording.preview(raw, plan)
