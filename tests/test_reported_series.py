"""Arithmetic fixtures are entirely synthetic. No transcript files or tool data."""

import copy
import json

import pytest

from triage import reported_series
from triage.trajectory import review

VALUES = "129/136/149/160/163/188/207"
ROW = f"时段内的 7 单，‘上一处理→支付开始’ 为 {VALUES} ms，无一小值。"
CAUSE = "延迟约 129–207ms（中位 ~149ms）"
EXPLAINS = "实测中位 149ms … 用户侧下单中位 241ms"
PRIVATE = "never-copy-the-report"


def root(**changes):
    return {
        "object": "boutique/Service/paymentservice",
        "mechanism": "network",
        "cause": CAUSE,
        "explains": EXPLAINS,
        "evidence": [PRIVATE, ROW],
        **changes,
    }


def record(*items):
    result = json.dumps({"root_causes": list(items), "explanation": PRIVATE}, ensure_ascii=False)
    req = {"id": "a", "function": {"name": "fetch_skill", "arguments": "{}"}}
    return {
        "messages": [
            {"role": "assistant", "tool_calls": [req]},
            {"role": "tool", "tool_call_id": "a", "content": PRIVATE},
            {"role": "assistant", "content": result},
        ],
        "tool_calls": [{"tool_call_id": "a", "tool_name": "fetch_skill", "result": {"status": "success"}}],
        "result": result,
    }


def inspect(*items):
    raw = record(*items)
    return reported_series.inspect(raw, review(raw))


def test_recomputes_only_the_stated_series_and_preserves_the_report():
    raw = record(root(evidence=[]), root())
    trace = review(raw)
    before = copy.deepcopy((raw, trace))
    view = reported_series.inspect(raw, trace)
    assert (raw, trace) == before
    assert view == {
        "version": 1,
        "report_turn": 2,
        "items": [
            {
                "claim": "root_causes.1",
                "source": "evidence.1",
                "count": 7,
                "min_ms": 129,
                "max_ms": 207,
                "median_ms": 160,
                "claims": [
                    {"field": "cause", "reported_ms": 149, "approximate": True, "delta_ms": 11},
                    {"field": "explains", "reported_ms": 149, "approximate": False, "delta_ms": 11},
                ],
            }
        ],
    }
    text = reported_series.markdown(view)
    assert "第 2 轮" in text and "第 4 个" in text and "高 11 毫秒" in text
    assert "root_causes.1.evidence.1" in text and "root_causes.1.explains" in text
    for hidden in (PRIVATE, VALUES, "241", "paymentservice"):
        assert hidden not in text + json.dumps(view)


def test_note_can_repeat_the_interval_and_compare_with_other_user_statistics():
    detail = (
        "CheckoutService→PaymentService 的 Charge 请求方向上被引入了约 129–207ms（中位 ~149ms）的延迟："
        "请求在 checkout 发起后要等 129–207ms 才被 paymentservice 处理，处理本身 <1ms。"
        "两端均未重启，延迟出现在 13:09:03–13:11:15 之间。"
    )
    explanation = (
        "下单接口多出的约 161–230ms 中的约 85–98%（实测中位 149ms），"
        "从而解释了用户侧下单中位 241ms、P99 263ms、以及 >180ms 的 13/310。"
        "不改变错误率（500 为 0、16 次下单 0 失败）。"
    )
    evidence = [
        "12:23:12 单：PlaceOrder 12.530000",
        f"12:22–12:26 的 7 单，'最后一次下游响应→payment 开始处理' 为 {VALUES} ms，无一小值",
    ]
    item = root(cause=detail, evidence=evidence, explains=explanation)
    assert inspect(item) == inspect(root())
    assert not inspect({**item, "cause": detail.replace("等 129", "等 140")})
    assert not inspect({**item, "explains": explanation.replace("149ms", "153ms")})
    assert not inspect({**item, "cause": detail + "上述结论不成立。"})


def test_unsorted_five_orders_with_repeated_values_in_an_alert():
    raw = record(
        root(
            mechanism="app",
            cause="耗时 1至12毫秒（中位数为9毫秒）",
            explains="用户侧下单中位数为25毫秒",
            evidence="全部5单，上一处理→支付开始依次为 12、7、1、7、10 毫秒",
        )
    )
    raw["analysis"] = raw.pop("result")
    raw["conversation_history"] = raw.pop("messages")
    view = reported_series.inspect(raw, review(raw))
    [item] = view["items"]
    assert item["source"] == "evidence" and item["median_ms"] == 7
    assert item["claims"] == [{"field": "cause", "reported_ms": 9, "approximate": False, "delta_ms": -2}]
    assert "低 2 毫秒" in reported_series.markdown(view)


@pytest.mark.parametrize("value", ["~149ms", "约为149ms", "≈149毫秒", "149ms左右"])
def test_approximate_statement_only_prompts_recalculation(value):
    view = inspect(root(cause=CAUSE.replace("~149ms", value), explains="用户侧下单中位 241ms"))
    assert view["items"][0]["claims"][0]["approximate"]
    text = reported_series.markdown(view)
    assert "近似" in text and "建议将" not in text and "错误" not in text


def test_can_use_a_single_direct_measured_claim_when_the_cause_only_supplies_range():
    view = inspect(root(cause="延迟约129–207ms"))
    assert [c["field"] for c in view["items"][0]["claims"]] == ["explains"]


@pytest.mark.parametrize(
    "evidence",
    [
        None,
        [],
        [{}],
        [ROW, ROW],
        [ROW, "另外 5 单，间隔为 6/7/8/9/10 ms"],
        ROW.replace("7 单", "9 单"),
        ROW.replace("7 单", "若干单"),
        ROW.replace("7 单", "3 单").replace(VALUES, "129/160/207"),
        ROW.replace("7 单", "6 单").replace("160/", ""),
        ROW.replace(" ms", ""),
        ROW.replace(" ms", "秒"),
        ROW.replace("160", "-160"),
        ROW.replace("160", "0"),
        ROW.replace("160", "16.0"),
        ROW.replace("160", "1 60"),
        ROW.replace("160", "…"),
        ROW.replace("160", "160ms"),
        ROW.replace("时段内", "其中"),
        "例如" + ROW,
        "前" + ROW,
        ROW + "只列出较慢的一部分",
        ROW + "？",
        ROW.replace("支付开始", "配送开始"),
        ROW.replace("上一处理→支付开始", "用户侧下单耗时"),
        ROW.replace("上一处理→支付开始", "支付开始→上一处理"),
    ],
)
def test_rejects_partial_ambiguous_or_differently_scoped_lists(evidence):
    assert inspect(root(evidence=evidence)) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"object": "shippingservice"},
        {"object": "paymentservice, cartservice"},
        {"mechanism": "unknown"},
        {"mechanism": None},
        {"mechanism": "cpu"},
        {"cause": CAUSE.replace("207", "208")},
        {"cause": CAUSE.replace("129", "130")},
        {"cause": "并非" + CAUSE},
        {"cause": CAUSE + "？"},
        {"cause": "用户侧下单" + CAUSE},
        {"cause": "PaymentService→CheckoutService 的" + CAUSE},
        {"cause": "延迟129–207ms", "explains": "用户侧下单中位149ms"},
        {"cause": "延迟129–207ms", "explains": "实测中位149ms（购物车接口）"},
        {"cause": "延迟129–207ms", "explains": "实测中位149"},
        {"explains": "实测中位 149ms？"},
        {"explains": "实测中位149ms，指的是用户侧下单总耗时"},
        {"explains": "实测中位149ms，实测中位151ms"},
        {"explains": "并非实测中位 149ms"},
        {"explains": "实测中位149ms，可能只是部分样本"},
        {"explains": "购物车接口实测中位149ms"},
        {"explains": "实测中位 155ms"},
        {"cause": CAUSE.replace("149", "160"), "explains": EXPLAINS.replace("149", "160")},
    ],
)
def test_requires_one_affirmative_claim_about_this_range(changes):
    assert inspect(root(**changes)) is None


def test_never_joins_two_root_causes_or_uses_hidden_fields():
    raw = record(root(evidence=[]), root(cause="另一时段", explains=""))
    raw["before"] = raw["answer"] = root()
    raw["messages"][1]["content"] = json.dumps(root())
    assert reported_series.inspect(raw, review(raw)) is None


@pytest.mark.parametrize(
    "damage", ["turn", "last", "role", "missing", "run", "record_only", "abstain", "tail"]
)
def test_requires_a_linked_completed_final_turn(damage):
    raw = record(root())
    trace = review(raw)
    if damage == "turn":
        trace["turns"] += 1
    if damage == "last":
        raw["messages"][-1]["content"] = "changed"
    if damage == "role":
        raw["messages"][-1]["role"] = "user"
    if damage == "missing":
        raw.pop("result")
    if damage == "run":
        raw["error"] = "failed"
    if damage == "record_only":
        raw["record_only"] = True
    if damage == "abstain":
        trace["state"] = "abstain"
    if damage == "tail":
        fence = chr(96) * 3
        raw["messages"][-1]["content"] = raw["result"] = f"{fence}json\n{raw['result']}\n{fence}\ndraft"
    assert reported_series.inspect(raw, trace) is None
    assert not reported_series.markdown(None)
