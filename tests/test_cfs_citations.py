"""Counters can locate the exact row. They cannot assign a Pod's delay to a particular container."""

from copy import deepcopy

import pytest
from test_trajectory_draft import load, prepare_one
from test_trajectory_review import POD, metric, record, sidecar_record

from scripts import cfs_citations as audit
from triage import cfs_citations as cc
from triage import reviewer, trajectory

LINE = "cartservice Pod CFS 限流 18%（启动以来）/30%（3/10 周期），只能用 20m 配额的 sidecar 解释"
WHY = {"why_not_ruled_out": "Pod 总计无法区分主容器和边车"}


def case(*steps, line=LINE, **edits):
    return sidecar_record(*(steps or [metric(3)]), **{"evidence": [line], "alternatives": [WHY], **edits})


def inspect(raw):
    return cc.inspect(raw, trajectory.review(raw))


def test_publish_numbers_without_exporting_pod_or_changing_review(tmp_path):
    raw = case()
    before = deepcopy(raw)
    (row,) = inspect(raw)
    assert row == {
        "issued": 1,
        "call": 1,
        "visible_from": 2,
        "line": 5,
        "answer_turn": 2,
        "root": 1,
        "evidence": 0,
        "service": "cartservice",
        "throttled": 3,
        "periods": 10,
        "alternatives": [0],
    }
    src, batch, spec = prepare_one(tmp_path, raw)
    out = (batch / "local/overview.md").read_text(encoding="utf8")
    assert "root_causes.1.evidence.0" in out and "root_causes.1.alternatives.0.why_not_ruled_out" in out
    assert "发出 #1，归档 #1" in out and "回包正文第 5 行" in out
    assert POD not in out and LINE not in out and WHY["why_not_ruled_out"] not in out
    assert raw == before == load(src)
    ticket = spec.parent.name
    assert load(batch / "packets" / f"{ticket}.json") == reviewer.packet(trajectory.review(raw), ticket)


@pytest.mark.parametrize(
    "text",
    [
        "cartservice 未见限流。请求失败率30%(3/10)",
        "cartservice CPU 限流，错误率 30%(3/10)",
        "cartservice Pod 限流 30%(3/10)，成本为 30%(3/10)",
        "cartservice 限流 31%(3/10)",
        "cartservice 限流 30%(3/0)",
        "cartservice 限流 30%(6/20)",
        "cartservice 限流 30%(3/10)，和 frontend 相同",
        "cartservice 限流 30%(3/10)，Pod cartservice-other-12345",
        "paymentservice 限流 30%(3/10)",
        "cartservice 被限流占比 30%（启动以来）",
        "cartservice 限流周期占比 3.30%(3/10)",
        "cartservice 限流 30%(3/10)，" + "x" * 4096,
        None,
        [],
        {},
    ],
)
def test_reject_confused_or_incomplete_readings(text):
    assert not inspect(case(line=text))


@pytest.mark.parametrize(
    "claim",
    [
        "并非只能由边车解释",
        "只能由主容器或边车解释",
        "只能由边车或主容器解释",
        "只能由边车解释？",
        "‘只能由边车解释’是错误的",
        "只能由边车解释不成立",
        "只能由边车解释，或是主容器",
        "无法确定是否只能由边车解释",
        "可能是 sidecar",
    ],
)
def test_never_infer_exclusive_attribution_from_a_mention(claim):
    (row,) = inspect(case(line="cartservice 限流 30%(3/10)，" + claim))
    assert row["alternatives"] == []


def test_one_account_with_unresolved_citation_does_not_invalidate_another():
    raw = case(evidence=["cartservice CPU 限流，失败率 30%(3/10)", LINE], alternatives=[{}, WHY])
    (row,) = inspect(raw)
    assert row["alternatives"] == [1] and row["evidence"] == 1


@pytest.mark.parametrize(
    "change",
    [
        {"mechanism": "network"},
        {"object": "shippingservice"},
        {"object": "unknown/cartservice"},
        {"object": "boutique/Deployment/cartservice (Pod cartservice-aaa-11111)"},
        {"object": "boutique/deployments/cartservice (RS cartservice-aaaaaaaab, Pod " + POD + ")"},
    ],
)
def test_only_supported_service_and_version(change):
    assert not inspect(case(**change))


def test_ambiguous_or_conflicting_metric_pages():
    assert not inspect(case(metric(3), metric(3)))
    assert not inspect(case(metric(3), metric(2, namespace="other")))
    raw = case(metric(2), metric(3))
    (row,) = inspect(raw)
    assert row["call"] == 2
    raw["tool_calls"][1]["result"]["data"] = "different page"
    assert not inspect(raw)


def test_all_learning_citations_verified_offline():
    source = record("FL04-r2")
    assert [r["line"] for r in inspect(source)] == [6, 11]
    expected = audit.run()
    assert (expected["checked"], expected["investigations"], expected["roots"]) == (27, 24, 24)
    assert expected["views"] == {
        "secondary": {"selected": 4, "same_name_as_extra": 3},
        "cpu": {"selected": 3, "same_name_as_extra": 1},
        "counter_match": {"selected": 3, "same_name_as_extra": 1},
        "sidecar_check": {"selected": 1, "same_name_as_extra": 1},
        "paired_text": {"selected": 1, "same_name_as_extra": 1},
    }
    assert [r["alternatives"] for r in expected["citations"]["FL04-r2"]] == [[0], []]
    (third,) = expected["citations"]["FL04-r3"]
    assert (third["issued"], third["call"], third["visible_from"], third["line"]) == (28, 29, 15, 11)
