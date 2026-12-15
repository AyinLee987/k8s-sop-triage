"""Check the scope of ambiguity without exporting the text or inferring a diagnosis."""

import json

import pytest
from test_trajectory_review import SECRET, sidecar_record

from scripts.review_worker import validate_trace
from triage import confidence, reviewer, trajectory


def option(kind, reason):
    return {"mechanism": kind, "why_not_ruled_out": reason, "would_separate": SECRET + " 无法区分"}


def classify(mechanism, alternatives, level="high"):
    return confidence.check(
        {"mechanism": mechanism, "alternatives": alternatives, "confidence": level}, trajectory.MECHANISMS
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "两者在现有观测上不可分",
        "无法区分客户端排队和传输等待",
        "从外部看两者预测的现象完全相同",
        "从旁路采样看两种放置在现象上完全等价。",
        "观测到的往返时间一模一样",
        "两个方案对页面级耗时预测相同",
        "目前分不清具体原因",
    ],
)
def test_details_and_cross_mechanism_ambiguity_have_different_checks(phrase):
    a = option("network", phrase)
    b = option("app", phrase)
    assert classify("network", [a]) == "mechanism_detail"
    assert classify("network", [a, b]) == classify("network", [b, a]) == "mechanism_overlap"
    assert classify("unknown", [a, b]) == "confidence_scope"
    assert classify("network", [a, option("app", "尚未遍历每个应用版本")]) == "mechanism_detail"
    assert classify("network", [a, b], "medium") is None
    assert classify("network", [a, b], "low") is None
    assert classify("network", [phrase]) == "confidence_conflict"


@pytest.mark.parametrize(
    "why",
    [
        "如果观测完全相同，则需要新的采样。",
        "另一个假设尚未验证",
        "我无法直接观察进程内部指标",
        "此前无法区分，现在已核实进程内等待。",
        "并非无法区分，两者结果已经不同",
        "两种机制观测并不完全相同",
        "到达耗时不完全相同",
        "看不到两者的实际通信方向。",
        "检查哪一端发起了请求",
        "是否完全等价需要再次验证",
        "从未声称两者的预测完全相同。",
        "两者预测相同吗？",
        "仍缺少实际记录",
        {},
        ["无法区分"],
        None,
    ],
)
def test_future_discriminator_and_conditional_scenarios_are_not_current_equivalence(why):
    assert classify("network", [option("app", why)]) is None


def test_legacy_missing_fields_do_not_invent_an_explicit_unknown_mechanism():
    assert classify(None, [option("app", "无法区分")]) == "confidence_conflict"
    assert classify("network", [option(["network"], "无法区分")]) == "confidence_conflict"
    assert classify("app", {"why_not_ruled_out": "无法区分"}) is None
    assert classify("unknown", []) is None


@pytest.mark.parametrize(
    "primary,other,code",
    [
        ("app", "app", "mechanism_detail"),
        ("app", "network", "mechanism_overlap"),
        ("unknown", "network", "confidence_scope"),
    ],
)
def test_only_observe_never_edit_or_export_raw_comparisons(primary, other, code):
    raw = sidecar_record(
        cause="RPC 返回较慢",
        confidence="high",
        mechanism=primary,
        alternatives=[option(other, SECRET + "，两者预测完全相同")],
    )
    trace = trajectory.review(raw)
    validate_trace(trace)
    assert SECRET not in json.dumps(trace) + reviewer.markdown(trace)
    assert len(trace["findings"]) == 1
    check = trace["findings"][0]
    assert (check["code"], check["action"]) == (code, "check")
    packet = reviewer.packet(trace, "ticket")
    assert not reviewer.propose(packet)["edits"]
    with pytest.raises(ValueError, match="outside allowed scope"):
        reviewer.candidate(
            raw,
            packet,
            {
                "digest": packet["digest"],
                "edits": [{"decision": "qualify", "finding": 0, "calls": check["calls"]}],
            },
        )
