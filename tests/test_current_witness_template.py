"""Exercise both complete prompt formats without passing hidden monitor fields to the solver."""

from statistics import median

import pytest

from triage import current_witness, monitor_witness, population_ranks, symptom_scope

OLDER = (
    "最近 75 秒前端处理了 5 个请求：3 个超过 180 毫秒（占 60.0%；这个系统正常时没有请求超过 180 毫秒），"
    "中位数 200 毫秒，90 分位 300 毫秒，99 分位 300 毫秒；返回 500 的请求 0 个；"
    "下单请求耗时中位数 200 毫秒（正常时约 10 到 20 毫秒）；下单 2 次，失败 0 次。"
)
CURRENT = (
    "最近 75 秒计入用户侧的前端请求共 5 个，其中 3 个耗时 ≥180 毫秒（约占 60.0%）。"
    "请求耗时中位数 200 毫秒，90 分位 300 毫秒，99 分位 300 毫秒。前端返回 HTTP 5xx 共 0 次。"
    "下单请求耗时中位数 200 毫秒。下单 2 次，失败 0 次（非 2xx）。"
)


def read(text):
    record = {"messages": [{"role": "user", "content": symptom_scope.MARKER + text}]}
    stats, ranks = symptom_scope.monitor(record), population_ranks.read(record)
    assert stats and ranks
    return stats, ranks


def test_current_median_has_the_same_witnesses_for_both_wordings():
    # Orders [100, 300] and [200, 200] can both fit these global ranks.
    old, new = read(OLDER), read(CURRENT)
    assert old[0] == new[0]
    assert monitor_witness.solve(*old) and monitor_witness.solve(*new) is None
    for pair in old, new:
        result = current_witness.solve(*pair)
        assert result is not None
        for side, n in (("minimum", 1), ("maximum", 2)):
            buckets = result[side]["buckets"]
            orders = [b["ms"] for b in buckets if b["checkout"] for _ in range(b["count"])]
            assert len(orders) == 2 and median(orders) == 200
            assert sum(t >= 180 for t in orders) == result[side]["slow_orders"] == n


@pytest.mark.parametrize("failed", [1, 2])
def test_non_2xx_count_can_equal_or_exceed_5xx(failed):
    text = CURRENT.replace("5xx 共 0", "5xx 共 1").replace("失败 0", f"失败 {failed}")
    stats, ranks = read(text + "其中 1 次前端 HTTP 500 对应卡种拒收（按请求编号核对）。")
    assert stats["failed"] == failed and stats["card_refusals"] == 1
    assert current_witness.solve(stats, ranks) is not None


def test_current_wording_does_not_allow_the_old_upper_median_to_replace_the_arithmetic_mean():
    # At integer ms the maximum is 180 and the other request is strictly faster.
    text = (
        "最近 75 秒计入用户侧的前端请求共 2 个，其中 1 个耗时 ≥180 毫秒（约占 50.0%）。"
        "请求耗时中位数 180 毫秒，90 分位 180 毫秒，99 分位 180 毫秒。前端返回 HTTP 5xx 共 0 次。"
        "下单请求耗时中位数 180 毫秒。下单 2 次，失败 0 次（非 2xx）。"
    )
    assert current_witness.solve(*read(text)) is None
    feasible = text.replace("下单请求耗时中位数 180", "下单请求耗时中位数 179.5")
    assert current_witness.solve(*read(feasible)) is not None


def test_inconsistent_template_markers_do_not_authorize_a_witness():
    stats, ranks = read(CURRENT)
    for change in ({"current_template": 1}, {"legacy_possible": True}):
        assert current_witness.solve(stats, ranks | change) is None
        assert monitor_witness.solve(stats, ranks | change) is None
