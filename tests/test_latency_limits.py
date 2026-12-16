"""Synthetic controls for statistical qualifiers and the exact failed HTTP operation."""

import pytest
from test_latency_counts import CARD, CART, note, preview, source

from triage import latency_sensitivity, wording

SHORT_CARD = "解释 1 个 HTTP 500；对延迟贡献为 0%"
SHORT_CART = "说明监控窗口之外的 4 个 /cart 500；对下单延迟贡献 0"


def _unchanged(raw):
    assert preview(raw) is None
    assert wording.preview(raw, None) is None
    timing = note(raw)
    assert not timing or timing["draft"] is None


def test_removing_the_rejection_can_really_leave_the_checkout_median_unchanged():
    raw = source(CARD)
    view = latency_sensitivity.inspect(raw, note(raw))
    assert view["kind"] == "conditional_card"
    assert view["orders"] == [8, 7] and view["removed_ms"] == 290
    assert view["before"]["checkout_p50_ms"] == 482
    # Condition on sample membership. Other ranks or counts need not stay fixed.
    assert view["if_included"]["historical"]["checkout_p50_ms"] == [482, 482]
    assert view["if_included"]["arithmetic_checkout_p50_ms"] == [482, 482]
    assert view["slow"] == [14, 13]


def test_zero_direct_membership_is_compatible_with_the_cart_summary():
    raw = source(CART, False)
    view = latency_sensitivity.inspect(raw, note(raw))
    assert view["kind"] == "outside_count"
    assert view["failed_requests"] == 4 and view["possible_500_members"] == 0


@pytest.mark.parametrize(
    "card,text,qualifier",
    [
        (True, CARD, "仅计算监控样本剔除该拒卡时下单中位数的变化。"),
        (True, SHORT_CARD, "仅限剔除该笔拒卡前后的统计差值。"),
        (True, CARD, "此处只比较样本重算结果。"),
        (True, SHORT_CARD, "延迟仅指下单 P50。"),
        (True, CARD, "此处只讨论下单中位数。"),
        (False, CART, "仅指这四笔失败在监控样本中的直接计数。"),
        (False, SHORT_CART, "只看监控样本中直接计入的请求数。"),
        (False, CART, "仅限该批样本重算后的结果。"),
    ],
    ids=[
        "remove-card",
        "difference",
        "recount",
        "p50",
        "median",
        "direct-count",
        "direct",
        "recalculate",
    ],
)
def test_a_statistical_qualification_is_not_a_causal_claim(card, text, qualifier):
    _unchanged(source(text, card, evidence=[qualifier]))


def _with_context(text, card, field, detail):
    if field == "cause":
        cause = "支付拒收 visa_electron" if card else "实例切换"
        return source(text, card, cause=cause + "，" + detail)
    return source(text, card, evidence=[detail])


@pytest.mark.parametrize("field", ["cause", "evidence"])
@pytest.mark.parametrize(
    "card,text,detail",
    [
        (False, CART, "只有POST /cart失败"),
        (False, SHORT_CART, "GET /cart正常，POST /cart报错"),
        (False, CART, "只有GET /cart/checkout失败"),
        (False, SHORT_CART, "只有GET /cart/empty失败"),
        (False, CART, "只有GET /product失败"),
        (False, SHORT_CART, "只有DELETE /cart失败"),
        (True, CARD, "只有POST /cart失败"),
        (True, SHORT_CARD, "只有GET /cart/checkout失败"),
        (True, CARD, "只有POST /cart/checkout/preview失败"),
        (True, SHORT_CARD, "只有POST /setCurrency失败"),
    ],
    ids=[
        "cart-post",
        "cart-get-and-post",
        "cart-checkout",
        "cart-subpath",
        "cart-product",
        "cart-delete",
        "checkout-cart",
        "checkout-get",
        "checkout-subpath",
        "checkout-currency",
    ],
)
def test_other_methods_routes_and_subpaths_cannot_supply_the_failure(card, text, detail, field):
    _unchanged(_with_context(text, card, field, detail))


@pytest.mark.parametrize("field", ["cause", "evidence"])
@pytest.mark.parametrize(
    "card,text,operation",
    [
        (True, CARD, "POST /cart/checkout"),
        (True, SHORT_CARD, "POST /cart/checkout"),
        (False, CART, "GET /cart"),
        (False, SHORT_CART, "GET /cart"),
    ],
    ids=["card", "short-card", "cart", "short-cart"],
)
def test_chinese_text_touching_the_matching_http_operation_is_allowed(card, text, operation, field):
    raw = _with_context(text, card, field, f"观察到{operation}失败")
    edit, change, _ = preview(raw)
    assert edit["code"] == "latency_contribution" and edit["calls"] == [1, 2]
    assert change["before"] == text and change["after"] != text


@pytest.mark.parametrize(
    "context",
    [
        "POST\n/product失败",
        "ＰＯＳＴ　／ｃａｒｔ失败",
        "POST /cart/checkout/失败",
        "POST /cart/checkout?trial=1失败",
        "POST /cart/checkout\u200b/other失败",
        {"method": "POST", "path": "/other"},
        {"http.req.method": "GET", "http.req.path": "/cart/checkout"},
        {"summary": ["仅比较下单Ｐ５０。"]},
        {"note": "去除拒卡订单重新计算下单时延"},
    ],
)
def test_decoded_or_nested_qualifiers_are_checked_before_editing(context):
    _unchanged(source(CARD, evidence=[context]))
