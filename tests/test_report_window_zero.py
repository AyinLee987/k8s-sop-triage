"""R289. Require local, literal evidence for a whole-ticket zero-contribution alert."""

import pytest

from scripts import report_window_zero as q
from scripts import secondary_audit
from triage.symptom_scope import MARKER

MONITOR = (
    MARKER
    + "最近 166 秒计入用户侧的前端请求共 424 个，其中 15 个耗时 ≥180 毫秒（约占 3.5%）。"
    "请求耗时中位数 75 毫秒，90 分位 95 毫秒，99 分位 320 毫秒。"
    "前端返回 HTTP 5xx 共 1 次。下单 18 次，失败 1 次（非 2xx）。"
)
TOTALS = (424, 15)
EFFECT = "对当前窗口 424 笔用户请求及其中 15 笔慢请求贡献均为 0"
THRESHOLD = "对 424 个采样请求和 15 个 ≥180 ms 请求贡献均为 0"
ONLY_TOTAL = "该次重置对用户采样窗 424 笔请求贡献 0 ms"


def test_read_counts_only_from_ticket_monitor():
    ticket = f"用户反馈：订单慢，另有 77 笔告警。\n{MONITOR}\n告警副本含 20 笔慢请求。"
    assert q.counts(ticket) == TOTALS
    old = (
        MARKER + "最近 120 秒前端处理了 20 个请求：2 个超过 180 毫秒"
        "（占 10.0%；这个系统正常时没有请求超过 180 毫秒），"
        "中位数 60 毫秒，90 分位 96 毫秒，99 分位 300 毫秒；"
        "返回 500 的请求 0 个；下单 1 次，失败 0 次。"
    )
    assert q.counts(old) == (20, 2)
    assert q.counts(MONITOR + "\n" + old) is None


@pytest.mark.parametrize(
    "ticket",
    [
        "",
        EFFECT,
        MONITOR.removeprefix(MARKER),
        MONITOR + "\n" + MONITOR,
        MONITOR + "\n" + MARKER + "不完整的第二行",
        MONITOR[:-1],
        MONITOR + "追加字段",
        MONITOR.replace("3.5%", "9.5%"),
        MONITOR.replace("失败 1 次", "失败 19 次"),
    ],
)
def test_missing_partial_ambiguous_or_inconsistent_monitor(ticket):
    assert q.counts(ticket) is None


@pytest.mark.parametrize("sentence", [EFFECT, THRESHOLD, ONLY_TOTAL])
def test_whole_sentence_offsets_are_in_original_unicode_characters(sentence):
    prefix = "切换期间一笔变慢。"
    text = prefix + sentence + "。"
    out = q.detect(text, TOTALS)
    assert set(out) == {"A", "B", "C"}
    assert out["C"] == [len(prefix), len(text) - 1]
    start, end = out["C"]
    assert text[start:end] == sentence
    expected = secondary_audit.ZERO.search(text)
    assert out["A"] == (list(expected.span()) if expected else None)
    start, end = out["B"]
    assert text[start:end] == ("贡献 0" if sentence == ONLY_TOTAL else "贡献均为 0")


def test_synthetic_other_counts_and_no_tuning_to_one_ticket():
    text = EFFECT.replace("424", "206").replace("15", "8")
    assert q.detect(text + "。", (206, 8))["C"] == [0, len(text)]
    assert q.detect(text + "。", TOTALS)["C"] is None


@pytest.mark.parametrize("sentence", [EFFECT, THRESHOLD])
def test_total_and_slow_count_are_bound_separately(sentence):
    text = sentence + "。"
    reference = q.detect(text, TOTALS)
    for counts in (None, (425, 15), (424, 16), (424, 14)):
        assert q.detect(text, counts) == {**reference, "C": None}


def test_never_infer_a_missing_slow_count_from_another_sentence():
    text = ONLY_TOTAL + "。"
    assert q.detect(text, (424, 16))["C"] == [0, len(ONLY_TOTAL)]
    assert q.detect(text, (423, 15))["C"] is None
    assert q.detect(text, None)["C"] is None


def test_broad_rules_point_to_first_pattern_even_without_monitor():
    text = "发布期贡献均为 0。对延迟贡献为 0。历史贡献 0。"
    assert q.detect(text, None) == {
        "A": [text.index("贡献为 0"), text.index("贡献为 0") + len("贡献为 0")],
        "B": [text.index("贡献均为 0"), text.index("贡献均为 0") + len("贡献均为 0")],
        "C": None,
    }


def test_broad_rules_do_not_relocate_an_earlier_unrelated_zero():
    prefix = "另一个接口贡献为 0。  "
    report = prefix + EFFECT + "。"
    hits = q.detect(report, TOTALS)
    assert hits["A"] == hits["B"]
    assert hits["A"][1] < len(prefix)
    assert hits["C"] == [len(prefix), len(prefix) + len(EFFECT)]


def test_duplicate_anchor_is_ambiguous_even_if_counts_match():
    assert q.detect(EFFECT + "。" + THRESHOLD + "。", TOTALS)["C"] is None


@pytest.mark.parametrize("unbound", ["对 424 笔请求", "对用户 424 笔前端请求"])
def test_matching_numbers_alone_do_not_anchor_the_ticket(unbound):
    text = unbound + "贡献为零。"
    assert q.detect(text, TOTALS)["C"] is None


def test_zero_slow_requests_still_require_matching_the_ticket():
    text = EFFECT.replace("15 笔慢请求", "0 笔慢请求").replace("均为 0", "均为零")
    assert q.detect(text, (424, 0))["C"] == [0, len(text)]
    assert q.detect(text, TOTALS)["C"] is None


@pytest.mark.parametrize("number", ["0.7", "0．5", "07", "1", "10"])
def test_nonzero_numeric_prefix_cannot_be_read_as_zero(number):
    for token in ("贡献为 ", "贡献均为 "):
        text = EFFECT.replace("贡献均为 0", token + number)
        assert q.detect(text + "。", TOTALS) == dict.fromkeys("ABC")


@pytest.mark.parametrize(
    "sentence",
    [
        "",
        "无可见贡献",
        "仅对当前 15 笔慢请求贡献为 0",
        "对用户采样窗 424 笔请求中的 15 笔慢请求贡献为 0",
        "对 424 个采样请求中成功的下单请求贡献为 0",
        "对历史窗口 424 笔用户请求贡献为 0",
        "解释了 1 个 HTTP 500，对下单延迟贡献为 0",
        "对 424 个采样请求和 15 个 ≥200 ms 请求贡献均为 0",
        "不能证明" + EFFECT,
        "证据不足以断言" + EFFECT,
        "若" + EFFECT + "则应该进一步核实",
        "仅对上半段而言，" + EFFECT,
        "只看成功请求，" + EFFECT,
        "猜测" + EFFECT,
        EFFECT + " 仍待证实",
        EFFECT + " 至 1 ms",
        EFFECT.replace("均为 0", "约为 0"),
        EFFECT.replace("均为 0", "未观察到"),
        EFFECT.replace("均为 0", "不超过 0.1%"),
        EFFECT.replace("均为 0", "上限为 0"),
        EFFECT.replace("均为 0", "可能为 0"),
        EFFECT.replace("均为 0", "接近零"),
        EFFECT.replace("均为 0", "并非为 0"),
        EFFECT.replace("均为 0", "均为 零点五"),
    ],
)
def test_partial_scope_uncertainty_and_qualified_zero_cannot_authorize_alert(sentence):
    result = q.detect(sentence + "。", TOTALS)
    assert result["C"] is None
    match = secondary_audit.ZERO.search(sentence)
    assert result["A"] == (list(match.span()) if match else None)
