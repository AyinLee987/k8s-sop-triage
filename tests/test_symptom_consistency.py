"""Require compatible complaints, effects and HTTP operations before suggesting a split."""

import json
from copy import deepcopy

import pytest
from test_latency_counts import CARD, CART, note, preview, source

from triage import frontend_failures, symptom_scope, trajectory, wording


def check(raw, *, allowed=False):
    saved = deepcopy(raw)
    trace = trajectory.review(raw)
    evidence = frontend_failures.evidence(raw, trace["events"])
    assert evidence
    view = symptom_scope.inspect(raw, trace, evidence)
    assert view["measurement"]["orders"] == 8
    assert view["measurement"]["slow"] == 14
    timing = note(raw)
    result = preview(raw)
    assert raw == saved
    assert (bool(view["separate"]), bool(timing), bool(result)) == (allowed,) * 3
    if allowed:
        assert timing["draft"] and result[0]["code"] == "latency_contribution"
    else:
        assert wording.preview(raw, None) is None


def complaint(raw, text):
    first = raw["messages"][0]
    first["content"] = first["content"].replace("用户反馈：页面变慢，没有报错。", text)
    return raw


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize(
    "text",
    [
        "用户反馈：页面变慢，没有报错，但下单返回 HTTP 403。",
        "用户反馈：页面变慢，没有报错。下单仍未完成。",
        "用户反馈：页面变慢，没有报错。购物车返回４０４。",
        "用户反馈：页面变慢，没有报错（支付也有异常）。",
        "用户反馈：页面变慢是上周的事，今天速度正常，也没有报错。",
        "用户反馈：页面变慢，没有报错。目前已恢复。",
        "用户反馈：有人说“页面变慢，没有报错。”，我这里只能看到拒绝付款。",
        "用户反馈：下单没提交成功，页面变慢，没有报错。",
        "付款失败。用户反馈：页面变慢，没有报错。",
        "用户反馈：页面变慢，没有报错。（有人怀疑是支付失败。）",
    ],
)
def test_a_slow_phrase_cannot_dismiss_another_complaint_or_a_recovery(text, card):
    check(complaint(source(CARD if card else CART, card), text))


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize(
    "text",
    [
        "页面变慢，没有报错。",
        "下单很慢，但没有报错。",
        "购物车要等很久，也没有报错。",
        "商城时快时慢：大部分请求正常，偶尔有页面要等很久，没有报错。",
        "有用户反馈商城变慢了，下单尤其慢；没有报错。",
        "商城页面明显变慢了，但没有报错；Pod 看起来都是正常的。",
        "有用户反馈下单要等很久才成功，浏览商品和购物车基本正常；没有报错。",
    ],
)
def test_supported_slow_complaints_still_receive_a_scoped_proposal(text, card):
    check(complaint(source(CARD if card else CART, card), "用户反馈：" + text), allowed=True)


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize(
    "detail",
    [
        "导致下单延迟增加 300ms",
        "导致主诉延迟",
        "造成了额外的用户等待",
        "拖慢结账",
        "使页面变慢",
        "增加了 ３００ 毫秒下单耗时",
        "下单时延延长了三秒",
        "对页面延迟有影响",
        "订单变慢与此有关",
        "用户请求因此多等了 200 毫秒",
    ],
)
@pytest.mark.parametrize("field", ["cause", "evidence", "alternatives"])
def test_positive_latency_statement_conflicts_with_zero_in_the_same_cause(card, detail, field):
    if field == "cause":
        info = ("支付拒收 visa_electron 卡种" if card else "实例切换") + "，" + detail
    else:
        info = [{"note": [detail]}]
    check(source(CARD if card else CART, card, **{field: info}))


@pytest.mark.parametrize(
    "card,op",
    [
        (True, "GET /cart/checkout"),
        (True, "POST /cart"),
        (False, "POST /cart"),
        (False, "GET /cart/checkout"),
        (False, {"method": "POST", "path": "/cart"}),
        (False, {"http.req.method": "GET", "http.req.path": "/cart?x=1"}),
    ],
)
def test_conflicting_method_or_route_stops_the_grouping_too(card, op):
    check(source(CARD if card else CART, card, evidence=[op]))


@pytest.mark.parametrize("card,op", [(True, "POST /cart/checkout"), (False, "GET /cart")])
def test_matching_operation_and_different_internal_mechanism_are_compatible(card, op):
    check(
        source(
            CARD if card else CART,
            card,
            evidence=[op + "失败"],
            alternatives=[{"note": "也可能是路由切换期间的传播延迟"}],
        ),
        allowed=True,
    )


def test_extra_attribution_can_be_in_the_explanation_itself():
    raw = source(CARD.replace("；对延迟", "；导致用户延迟增加 100ms；对延迟"))
    check(raw)


def test_consistent_statement_cannot_cover_a_second_conflicting_one():
    raw = source(CART, False)
    report = json.loads(raw["result"])
    duplicate = deepcopy(report["root_causes"][1])
    duplicate["evidence"] = ["使页面变慢"]
    report["root_causes"].append(duplicate)
    raw["messages"][-1]["content"] = raw["result"] = json.dumps(report)
    check(raw)


@pytest.mark.parametrize("role", ["user", "developer", "system"])
def test_follow_up_can_invalidate_the_complaint_even_when_the_counts_remain_visible(role):
    raw = source(CARD)
    raw["messages"].insert(-1, {"role": role, "content": "用户刚确认还存在支付失败。"})
    check(raw)


@pytest.mark.parametrize("field", ["cause", "evidence", "alternatives"])
def test_internal_whitespace_does_not_hide_an_extra_latency_claim(field):
    check(source(CART, False, **{field: "实例切换导致下单　延 迟增 加300ms"}))
