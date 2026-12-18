"""Local wording changes must not hide other statements or merge resource types."""

import json
from copy import deepcopy

import pytest
from test_decision_qualification import _pending
from test_decision_scope import _scenario

from triage import decision_context as review


def _inspect(history, pending):
    before = deepcopy((history, pending))
    note = review.inspect(history, pending, prompt=history[0]["content"])
    assert before == (history, pending)
    text = json.dumps(note, ensure_ascii=False)
    for value in ("secret", "private", "paymentservice", "shippingservice", "拒卡", "500", "visa_electron"):
        assert value not in text
    return note


@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("leading", ["", "   ", "\r\n   "])
def test_only_visible_preamble_lines_and_stable_numbers(card, newline, leading):
    history, report = _scenario(card)
    pending = _pending(report, True)
    pending["reasoning_content"] = "private 窗口外，贡献为0，无影响"
    assert not _inspect(history, pending)["preamble"]
    prefix = "private\n\n贡献为０．００％，窗口之外。\n仍需核实是否无影响。\n"
    pending["content"] = leading + (prefix + pending["content"]).replace("\n", newline)
    extra = int("\n" in leading)
    note = _inspect(history, pending)
    assert note["field"] == "root_causes.1.explains" and note["has_preamble"]
    assert note["preamble"] == [
        {"line": 3 + extra, "markers": ["zero", "outside"]},
        {"line": 4 + extra, "markers": ["no_effect"]},
    ]
    assert note["items"] == [] and not note["report"]


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("frame", [True, False])
def test_local_edit_and_provider_fields_are_not_additional_matches(card, frame):
    history, report = _scenario(card)
    pending = _pending(report, frame)
    pending.update(provider_specific_fields={"refusal": None}, reasoning_content="private 贡献为 0")
    assert _inspect(history, pending) == {
        "version": 1,
        "field": "root_causes.1.explains",
        "has_preamble": False,
        "preamble": [],
        "items": [],
        "report": {},
    }


@pytest.mark.parametrize(
    "subject,reference",
    [
        ("boutique/Service/paymentservice", "same_reference"),
        ("boutique/deployment/paymentservice", "different_kind"),
        ("boutique/pod/paymentservice-abcdef01-abcde", "unresolved"),
        ("paymentservice", "unresolved"),
        ("paymentservice 与 shippingservice", "group"),
        ("frontend（切换到 paymentservice）", "other_service"),
        ("private", "unnamed"),
    ],
)
@pytest.mark.parametrize("marked", [False, True])
def test_service_text_alone_is_not_resource_or_causal_identity(subject, reference, marked):
    history, report = _scenario(True)
    report["root_causes"][1]["object"] = "boutique/Service/paymentservice"
    report["not_causes"] = [
        {"object": "frontend", "why": "private"},
        {"object": subject, "why": "对延迟无影响" if marked else "其他观察"},
    ]
    result = _inspect(history, _pending(report, True))
    if not marked and reference in ("other_service", "unnamed"):
        assert result["items"] == []
    else:
        assert result["items"] == [
            {
                "item": "not_causes.1",
                "reference": reference,
                "markers": {"why": ["no_effect"]} if marked else {},
            }
        ]


def test_only_fixed_labels_for_nested_private_fields_and_never_join_siblings():
    history, report = _scenario(True)
    report["root_causes"][0]["explains"] = "无影响"
    report["not_causes"] = [
        {"object": "private", "secret": {"private": ["贡献为零", "窗口外", "窗口之外"]}},
        {"object": "private", "why": ["无", "影响"]},
    ]
    result = _inspect(history, _pending(report, False))
    assert result["items"] == [
        {"item": "root_causes.0", "reference": "other_service", "markers": {"explains": ["no_effect"]}},
        {"item": "not_causes.0", "reference": "unnamed", "markers": {"other": ["outside", "zero"]}},
    ]


@pytest.mark.parametrize(
    "text",
    [
        "贡献0.5%",
        "贡献为 0.01%",
        "贡献 0.050",
        "贡献0e4",
        "贡献为０．５０％",
        "贡献为零点一",
        "贡献01",
        "未找到记录",
    ],
)
def test_nonzero_rates_do_not_trigger_numeric_zero(text):
    assert not review._markers(text)


@pytest.mark.parametrize(
    "text",
    [
        "耗时正常，与延迟无关",
        "和本次下单时延无关",
        "跟请求的耗时无关",
        "与此次的整体延迟完全无关",
        "与 端到端 响应时间 无关",
        "与慢请求毫无关联",
        "不能认定与结账延迟无关。",
    ],
)
def test_latency_mentions_are_review_locations_even_in_qualifications(text):
    assert review._markers(text) == ["no_effect"]


@pytest.mark.parametrize(
    "text",
    [
        "与日志无关",
        "与重试无关，但需调查耗时",
        "本次下单时延过长",
        "与延迟无关键信息",
        "与延迟关系未知",
        "与延迟有直接关系",
        "和日志里提到的延迟无关",
    ],
)
def test_neither_unrelated_subjects_nor_latency_alone_trigger_a_marker(text):
    assert not review._markers(text)


@pytest.mark.parametrize("card", [True, False])
def test_keep_related_conclusions_visible_without_modifying_the_preview(card):
    history, report = _scenario(card)
    report["root_causes"][1]["evidence"] = ["private", "与延迟无关"]
    report["explanation"] = "private 和整体耗时无关"
    report["unexplained"] = ["与延迟", "无关"]
    pending = _pending(report, True)
    pending["reasoning_content"] = "private 与延迟无关"
    note = _inspect(history, pending)
    assert note["items"] == [
        {
            "item": "root_causes.1",
            "reference": "selected",
            "markers": {"evidence": ["no_effect"]},
        }
    ]
    assert note["report"] == {"explanation": ["no_effect"]}
    assert note["preamble"] == []


@pytest.mark.parametrize("mode", ["prompt", "signature", "again", "withdraw", "tail", "source", "edited"])
def test_context_cannot_make_an_ineligible_proposal_eligible(mode):
    history, report = _scenario(False)
    pending = _pending(report, True)
    prompt = history[0]["content"]
    if mode == "prompt":
        prompt += " altered"
    if mode == "signature":
        pending["thought_signature"] = "private"
    if mode == "again":
        pending["content"] += "\n" + pending["content"]
    if mode == "withdraw":
        pending["content"] = "以下仅供示例\n" + pending["content"]
    if mode == "tail":
        pending["content"] += "\n撤回"
    if mode == "source":
        history[-1]["content"] = "private"
    if mode == "edited":
        proposal = review.decision_qualification.preview(history, pending, prompt=prompt)
        pending = _pending(proposal.report, True)
    assert review.inspect(history, pending, prompt=prompt) is None
