"""Service-wide reopening must not leave another claim on that service unresolved."""

from copy import deepcopy

import pytest
from test_trajectory_review import ARGS, log_trace, revise_answer, two_empty

from scripts.review_worker import validate_trace
from triage.reviewer import candidate, packet
from triage.trajectory import parse_report, review


def _task(raw):
    trace = review(raw)
    validate_trace(trace)
    return packet(trace, "ticket")


def _reply(task, index):
    finding = task["trace"]["findings"][index]
    return {
        "digest": task["digest"],
        "edits": [{"finding": index, "calls": finding["calls"], "decision": "reopen"}],
    }


def _assert_check(raw, count=1):
    task = _task(raw)
    findings = task["trace"]["findings"]
    assert len(findings) == count
    for index, finding in enumerate(findings):
        assert (
            finding["code"] == "empty_logs_exclusion"
            and finding["service"] == "shippingservice"
        )
        assert finding["action"] == "check"
        with pytest.raises(ValueError, match="outside allowed scope"):
            candidate(raw, task, _reply(task, index))


@pytest.mark.parametrize("position", [0, 1])
@pytest.mark.parametrize(
    "other,count",
    [
        ({"object": "shippingservice", "why": "日志无错误，Pod 正常"}, 2),
        ({"object": "SHIPPINGSERVICE", "why": "完整调用树证明该服务未被调用"}, 1),
        ({"object": "cartservice、shippingservice", "why": "链路未经过这两个服务"}, 1),
    ],
)
def test_duplicate_or_independent_exclusion_is_never_partially_reopened(
    other, count, position
):
    raw = two_empty()
    revise_answer(raw, lambda report: report["not_causes"].insert(position, other))
    _assert_check(raw, count)


@pytest.mark.parametrize("section", ["root_causes", "not_causes"])
@pytest.mark.parametrize(
    "target",
    [
        "shippingservice",
        "boutique/Deployment/shippingservice",
        "pod/shippingservice-x/server",
        "boutique/Pod/shippingservice-other/log-shipper",
        "shippingservice（业务容器）",
    ],
)
def test_service_wide_reopen_would_overlap_even_a_pod_or_container_claim(
    section, target
):
    raw = two_empty()
    other = (
        {
            "object": target,
            "role": "secondary",
            "mechanism": "unknown",
            "cause": "等待原因待核对",
        }
        if section == "root_causes"
        else {"object": target, "why": "该对象已有独立的链路证据"}
    )
    revise_answer(raw, lambda report: report[section].append(other))
    _assert_check(raw)


@pytest.mark.parametrize(
    "target",
    [
        "shippingservice2",
        "shippingservice_proxy",
        "old-shippingservice",
        "cartservice (image: shippingservice)",
    ],
)
def test_similar_names_and_mentions_outside_the_subject_do_not_block_reopening(target):
    raw = two_empty()
    other = {
        "object": target,
        "cause": "排查 shippingservice 时发现此处等待",
        "mechanism": "network",
    }
    revise_answer(raw, lambda report: report["root_causes"].append(other))
    task = _task(raw)
    answer = candidate(raw, task, _reply(task, 0))["suggested_answer"]
    assert answer["root_causes"] == [other]
    assert [r["object"] for r in answer["not_causes"]] == ["currencyservice"]


@pytest.mark.parametrize(
    "obj",
    [
        "shippingservice-x",
        "shippingservice（仅业务容器）",
        "shippingservice, shippingservice",
    ],
)
def test_the_edited_object_itself_still_requires_an_exact_service_list(obj):
    raw = two_empty()
    revise_answer(raw, lambda report: report["not_causes"][0].update(object=obj))
    _assert_check(raw)


@pytest.mark.parametrize("section", ["root_causes", "not_causes"])
def test_overlap_blocks_only_the_affected_service_in_a_group(section):
    shipping = ("no_data", ARGS, "No logs")
    currency = ("no_data", {**ARGS, "pod_name": "currencyservice-y"}, "No logs")
    raw = log_trace([shipping, currency], [currency, shipping])
    other = (
        {
            "object": "shippingservice",
            "role": "primary",
            "cause": "进程阻塞",
            "mechanism": "app",
        }
        if section == "root_causes"
        else {"object": "shippingservice", "why": "链路计时另有依据"}
    )
    revise_answer(raw, lambda report: report[section].append(other))
    original = deepcopy(raw)
    task = _task(raw)
    first, second = task["trace"]["findings"]
    assert (first["service"], first["action"], first["calls"]) == (
        "shippingservice",
        "check",
        [1, 4],
    )
    assert (second["service"], second["action"], second["calls"]) == (
        "currencyservice",
        "reopen",
        [2, 3],
    )
    with pytest.raises(ValueError, match="outside allowed scope"):
        candidate(raw, task, _reply(task, 0))
    answer = candidate(raw, task, _reply(task, 1))["suggested_answer"]
    assert answer["not_causes"][0]["object"] == "shippingservice"
    assert answer[section][-1] == other
    assert answer["unexplained"][:-1] == parse_report(raw)["unexplained"]
    assert answer["unexplained"][-1].startswith("currencyservice 待核实")
    assert raw == original
