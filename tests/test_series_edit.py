"""Only synthetic reports and visible, locally constructed final messages."""

import copy
import json

import pytest

from triage import reported_series, series_edit
from triage.trajectory import parse_report

PRIVATE = "do-not-copy-raw-content"
VALUES = "138/144/157/173/188/201/224"
ROW = f"12:22–12:26 的 7 单，'最后一次下游响应→payment 开始处理' 为 {VALUES} ms，无一小值"
CAUSE = "延迟约 138–224ms（中位 ~157ms）"
EXACT = "实测中位 157ms"
REPLACEMENT = "所列 7 笔样本的中位数为 173 毫秒"


def root(**changes):
    return {
        "object": "boutique/Deployment/checkoutservice",
        "mechanism": "network",
        "cause": CAUSE,
        "explains": EXACT,
        "confidence": 0.88,
        "evidence": [PRIVATE, ROW],
        **changes,
    }


def inputs(*items):
    text = json.dumps({"root_causes": items, "explanation": PRIVATE}, ensure_ascii=False)
    record = {"result": text, "messages": [{"role": "assistant", "content": text}]}
    trace = {"state": "no_flags", "turns": 1}
    return parse_report(record), reported_series.inspect(record, trace)


def test_replace_only_the_exact_span_even_when_the_same_number_occurs_in_other_fields():
    cause = (
        "CheckoutService→PaymentService 的 Charge 请求方向上被引入了约 138–224ms（中位 ~157ms）的延迟："
        "在请求发起后要等 138–224ms 才开始处理，处理本身 <1ms。延迟出现在 12:23:12–12:24:00 之间。"
    )
    evidence = ["12:23:12 单：PlaceOrder 12.157000", ROW]
    prefix = "  下单接口多出的约 157–237ms 中的约 85–98%（  "
    phrase = "实测\t中位  157 ms"
    suffix = (
        " ），从而解释了用户侧下单中位 157ms、P99 257ms、以及 >180ms 的 17/314（长尾几乎全部是下单请求）；"
        "不改变错误率（500 为 0、16 次下单 0 失败），与'只是慢、不报错'一致。"
    )
    item = root(cause=cause, evidence=evidence, explains=prefix + phrase + suffix)
    report, view = inputs(root(evidence=[]), item)
    original = copy.deepcopy((report, view))
    edits = series_edit.propose(report, view)
    assert original == (report, view)
    assert edits == [
        {
            "field": "root_causes.1.explains",
            "start": len(prefix),
            "end": len(prefix + phrase),
            "replacement": REPLACEMENT,
            "code": "series_median",
            "basis": "root_causes.1.evidence.1",
        }
    ]
    [edit] = edits
    text = item["explains"]
    assert text[: edit["start"]] + edit["replacement"] + text[edit["end"] :] == prefix + REPLACEMENT + suffix
    assert PRIVATE not in json.dumps(edits)


@pytest.mark.parametrize(
    "phrase", [EXACT, "实测的中位数为 157 毫秒", "实测 P50 157 MS", "实测 p50=157ms", "实测中位数：\t157ms"]
)
def test_preserve_outer_spacing_and_independent_user_side_value(phrase):
    prefix, suffix = " \t  ", " … 用户侧下单中位 157ms。 "
    report, view = inputs(root(cause="延迟 138–224ms", explains=prefix + phrase + suffix))
    [edit] = series_edit.propose(report, view)
    assert report["root_causes"][0]["explains"][edit["start"] : edit["end"]] == phrase
    assert edit["replacement"] == REPLACEMENT


@pytest.mark.parametrize("prefix", ["", "约"])
def test_multiple_roots_recompute_independently_and_handle_a_string_source_with_repeated_values(prefix):
    second = root(
        cause=f"间隔 1–12 毫秒（中位 {prefix}9 毫秒）",
        evidence="全部 5 单，上一处理→支付开始为 12、7、1、7、10 毫秒",
        explains="实测中位 9 毫秒。",
    )
    report, view = inputs(root(), root(evidence=[]), second)
    first, *others = series_edit.propose(report, view)
    assert first["field"] == "root_causes.0.explains"
    assert view["items"][1]["median_ms"] == 7
    if not prefix:
        assert others == []
        return
    [other] = others
    assert other["field"] == "root_causes.2.explains"
    assert other["basis"] == "root_causes.2.evidence"
    assert other["replacement"] == "所列 5 笔样本的中位数为 7 毫秒"


@pytest.mark.parametrize(
    "why",
    [
        "实测中位 ~157ms",
        "实测中位 157ms 左右",
        "实测约中位 157ms",
        "实测中位≈157ms",
        "实测中位 157ms，另一个时段",
        "实测中位 157ms，指用户的总等待时间",
        "实测中位 157ms；此处为原文转述",
        "实测中位 157ms，用户侧下单中位 211ms。上述数值有误",
        "实测中位 157ms，用户侧下单中位 211ms。12:01–12:09",
        "实 测中位157ms",
        "实测中位157m s",
        "实测P50157ms",
        "实测中位1 57ms",
        "实测中位15\t7ms",
        "实测中位 157.0ms",
        "实测中位157ms？",
        "实测中位157ms，并非实测",
        "实测中位157ms，实测中位157ms",
        "实测中位157ms，实测中位149ms",
        "用户侧下单实测中位157ms",
        "用户端下单中位157ms",
        "“实测中位157ms”",
        "原文为实测中位157ms",
        "不是实测中位157ms",
        "上个时段实测中位157ms",
        "下单接口多出的约 160–225ms 中的约 91%（实测中位157ms)",
        "下单接口多出的约 160–225ms 中的约 91%（实测中位157ms），部分样本",
        None,
    ],
)
def test_no_ambiguous_or_approximate_edits(why):
    assert not series_edit.propose(*inputs(root(explains=why)))


@pytest.mark.parametrize(
    "changes",
    [
        {"evidence": [ROW, ROW]},
        {"evidence": [ROW, "这里只列了部分样本"]},
        {"evidence": ["上述样本不完整", ROW]},
        {"evidence": [ROW, "该列表并非对应此次测量"]},
        {"evidence": [ROW, "该间隔来自另一窗口"]},
        {"evidence": ROW.replace("7 单", "9 单")},
        {"evidence": ROW.replace("173", "1 73")},
        {"cause": CAUSE.replace("224", "225")},
        {"cause": CAUSE.replace("~157", "158")},
        {"cause": CAUSE.replace("~157", "157"), "explains": "用户侧下单中位157ms"},
        {"cause": CAUSE.replace("~157", "157"), "explains": "实测中位约157ms"},
        {"cause": CAUSE + "：后续证实该值有误"},
        {"object": "frontend"},
        {"mechanism": "unknown"},
    ],
)
def test_requires_complete_matching_evidence_and_never_edits_cause_alone(changes):
    assert not series_edit.propose(*inputs(root(**changes)))


def test_an_existing_view_cannot_redirect_an_edit_or_override_the_arithmetic():
    report, view = inputs(root())
    for change in (
        {"claim": "root_causes.0.cause"},
        {"source": "evidence.0"},
        {"median_ms": 157},
        {"count": 99},
        {"claims": []},
    ):
        stale = copy.deepcopy(view)
        stale["items"][0].update(change)
        assert not series_edit.propose(report, stale)
    assert not series_edit.propose(report, {**view, "items": view["items"] * 2})
    report["root_causes"][0]["evidence"][1] = ROW.replace("173", "180")
    assert not series_edit.propose(report, view)


@pytest.mark.parametrize("report,view", [(None, None), ({}, {}), ({"root_causes": []}, None)])
def test_missing_inputs(report, view):
    assert series_edit.propose(report, view) == []


@pytest.mark.parametrize(
    "extra", ["前者统计全部订单，与上列七笔无关。", "上文指另一批数据。", "若满足即可执行。"]
)
def test_following_user_statistic_cannot_hide_a_disclaimer(extra):
    report, view = inputs(root(explains=EXACT + "，用户侧下单中位 210ms。" + extra))
    assert view and not series_edit.propose(report, view)


@pytest.mark.parametrize("bounds", ["75–80", "90–95", "83–78", "79", "99.3", "50%–75"])
def test_never_make_an_existing_proportion_incompatible_with_the_median(bounds):
    report, view = inputs(root(explains=f"下单多出的 198–202ms 中的 {bounds}%（{EXACT}）"))
    assert view and not series_edit.propose(report, view)


def test_separate_exclusions_of_mechanisms_do_not_override_a_complete_sample():
    report, view = inputs(
        root(evidence=[ROW, "对照调用均很快，故不是服务重启", "请求逐笔完成，不是进程停顿。"])
    )
    assert len(series_edit.propose(report, view)) == 1
    for row in ["该列表不是本次测量", "不是实测，不是进程停顿", "对照请求，不是进程停顿的数据"]:
        assert not series_edit.propose(*inputs(root(evidence=[ROW, row])))
