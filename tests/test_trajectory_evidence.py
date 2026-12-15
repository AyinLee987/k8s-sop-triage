"""Synthetic controls for review permissions. No historical records are read."""

import json

import pytest

from scripts.review_worker import validate_trace
from test_trajectory_review import (
    ARGS,
    SECRET,
    assert_scope_check,
    log_trace,
    metric,
    revise_answer,
    sidecar_log,
    sidecar_record,
    two_empty,
)
from triage.reviewer import candidate, packet, propose
from triage.trajectory import normalize, review


def screening(raw):
    trace = review(raw)
    validate_trace(trace)
    assert SECRET not in json.dumps(trace)
    assert SECRET not in json.dumps(normalize(raw))
    return trace


def exclusion(raw, expected="check"):
    trace = screening(raw)
    assert len(trace["findings"]) == 1
    finding = trace["findings"][0]
    assert finding["code"] == "empty_logs_exclusion" and finding["action"] == expected
    task = packet(trace, "ticket")
    reply = {
        "digest": task["digest"],
        "edits": [{"finding": 0, "calls": finding["calls"], "decision": "reopen"}],
    }
    if expected == "check":
        with pytest.raises(ValueError, match="outside allowed scope"):
            candidate(raw, task, reply)
    else:
        assert candidate(raw, task, reply)["state"] == "proposed"
    return trace


@pytest.mark.parametrize(
    "extra",
    [
        {"alternatives": ["Pod 级聚合无法区分具体容器", "但已取得逐容器计数，主容器没有被限流"]},
        {"evidence": ["#3 同一窗口逐容器数据确认边车 9/10，主容器 0/10"]},
        {"explains": "仅解释低优先级请求，尚不能判断对下单有什么影响"},
        {"observations": {"independent_check": SECRET}},
    ],
)
def test_independent_material_survives_review(extra):
    proof = ("kubernetes_jq_query", {}, "cartservice-abcdef-12345 server:0/10 log-shipper:9/10 " + SECRET)
    raw = sidecar_record(metric(), sidecar_log(), proof, **extra)
    screening(raw)
    assert_scope_check(raw)


def test_only_one_unqualified_container_alternative_with_no_extra_evidence():
    raw = sidecar_record(alternatives="Pod 汇总读数无法确定哪个容器被限流", evidence=[])
    task = packet(screening(raw), "ticket")
    assert propose(task)["edits"] == [{"finding": 0, "calls": [1, 2], "decision": "qualify"}]


BASE = {**ARGS, "container_name": "server"}
EMPTY = ("no_data", BASE, "No logs")


@pytest.mark.parametrize(
    "change",
    [
        {"container_name": "log-shipper"},
        {"container": SECRET},
        {"all_containers": True},
        {"previous": True},
        {"previous_logs": True},
        {"extra": SECRET},
    ],
)
def test_other_log_stream_does_not_cover_an_application_failure(change):
    other = ("success", {**BASE, **change}, SECRET)
    trace = exclusion(log_trace([EMPTY], [EMPTY], [other]))
    assert trace["findings"][0]["calls"] == [1, 2]
    assert trace["events"][0]["follow_up"] is None


@pytest.mark.parametrize("change", [{"limit": 1}, {"filter": SECRET}, {"start_time": "-10"}])
def test_same_stream_follow_up_does_not_guarantee_coverage(change):
    trace = exclusion(log_trace([EMPTY], [("success", {**BASE, **change}, SECRET)]))
    assert trace["events"][0]["follow_up"] == 2


def test_prior_or_parallel_result_is_not_a_follow_up_but_a_wider_retry_is():
    wider = ("success", {**BASE, "start_time": "-300"}, SECRET)
    exclusion(log_trace([wider], [EMPTY]))
    exclusion(log_trace([EMPTY, wider]))
    trace = screening(log_trace([EMPTY], [wider]))
    assert trace["events"][0]["follow_up"] == 2
    assert not trace["findings"]


@pytest.mark.parametrize(
    "params",
    [
        {"previous": True},
        {"container_name": "log-shipper"},
        {"limit": 0},
        {"extra": SECRET},
    ],
)
def test_no_reopen_on_unsupported_selection(params):
    exclusion(two_empty(**params))


@pytest.mark.parametrize(
    "gap",
    [
        "checkoutservice PlaceOrder→payment 并无延迟，异常发生于邮件通知阶段",
        "checkoutservice PlaceOrder→payment 延迟 0ms",
        "checkoutservice PlaceOrder→payment 耗时 0.0 毫秒",
        "checkoutservice PlaceOrder→payment 后的配送等待 325ms",
    ],
)
def test_no_timed_gap_on_denial_zero_or_other_stage(gap):
    raw = two_empty()
    revise_answer(raw, lambda a: a.update(unexplained=[gap]))
    assert not exclusion(raw)["gaps"]


@pytest.mark.parametrize(
    "gap",
    [
        "checkoutservice PlaceOrder→payment 可能等待 370ms，尚未证实",
        "checkoutservice PlaceOrder→payment went through 耗时 370ms",
        "checkoutservice PlaceOrder→payment 耗时 370ms 已解释，剩余为其他请求",
        "checkoutservice 准备阶段（[PlaceOrder] → payment went through）耗时 110–320ms，需核对调用链",
        "checkoutservice 观测 [PlaceOrder] 至 [payment] 等待约 0.3 秒",
    ],
)
def test_annotated_or_uncertain_intervals_are_leads_only(gap):
    raw = two_empty()
    revise_answer(raw, lambda a: a.update(unexplained=[gap]))
    assert exclusion(raw)["gaps"][0]["stage"] == "checkout_before_payment"


@pytest.mark.parametrize(
    "extra",
    [
        {"why": "日志没有返回，不能据此判断正常。本次请求的完整调用树已证实未访问该服务。"},
        {"why": "日志无错误，全部请求的 p99 仅 0.003 秒"},
        {"why": "“日志无错误，Pod 正常”是待验证的假设"},
        {"why": "日志无异常；独立审计已排除该服务"},
        {"evidence": [SECRET]},
        {"object": "shippingservice (image: loadgenerator)"},
    ],
)
def test_exclusion_with_context_is_not_replaceable(extra):
    raw = two_empty()
    revise_answer(raw, lambda a: a["not_causes"][0].update(extra))
    exclusion(raw)


@pytest.mark.parametrize("reason", ["日志无错误，Pod 正常", "Pod Ready，日志中没有异常。", "日志无报错"])
def test_plain_exclusion_in_same_current_container_is_still_reviewable(reason):
    raw = log_trace([EMPTY], [EMPTY])
    revise_answer(raw, lambda a: a["not_causes"][0].update(why=reason))
    revise_answer(
        raw, lambda a: a.update(unexplained=["checkoutservice: [PlaceOrder] -> [payment] 等待约 125.5 毫秒"])
    )
    trace = exclusion(raw, "reopen")
    assert trace["findings"][0]["calls"] == [1, 2]


def follow_up(total=2, display="all 2 logs", limit=3, change="", **params):
    separator = "=" * 80
    text = "\n".join(
        [
            SECRET,
            SECRET,
            separator,
            "LOG QUERY METADATA",
            separator,
            f"Total logs found before filtering: {total}",
            f"Display: Showing {display}",
            separator,
        ]
    )
    raw = log_trace([EMPTY], [("success", {**BASE, "limit": limit, **params}, text)])
    raw["tool_calls"][1]["result"]["data"] = text + change
    return raw


def test_full_visible_page_despite_different_limits():
    assert not screening(follow_up())["findings"]
    # Neither a conflicting parameter nor a different stream can be overridden by a footer.
    exclusion(follow_up(filter=SECRET))
    exclusion(follow_up(previous=True))
    exclusion(follow_up(container_name="log-shipper"))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 1},
        {"display": "all 2 filtered logs"},
        {"total": 3},
        {"change": "x"},
        {"limit": 25, "total": 38, "display": "latest 2 of 38 logs (36 omitted)"},
        {"limit": 25, "total": 4, "display": "all 4 logs"},
        {"limit": 25, "display": "all 2 logs\nDisplay: Showing all 2 logs"},
    ],
)
def test_never_assume_full_coverage_from_equal_limit_or_unverified_footer(kwargs):
    exclusion(follow_up(**kwargs))
