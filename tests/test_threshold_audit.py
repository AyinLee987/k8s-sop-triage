"""Known document layout with synthetic values, thresholds and duplicate pages."""

import pytest
from test_monitor_population import _case, _order

from scripts import threshold_audit as audit
from triage import tool_coach


def test_integer_boundaries_and_a_non_counterexample():
    assert audit.counts([99, 100, 179, 180, 181, 999, 1000]) == [7, 6, 4, 3]
    assert audit.counts([50, 99, 181, 250]) == [4, 2, 2, 2]
    assert audit.counts([]) == [0, 0, 0, 0]


@pytest.mark.parametrize("invalid", [100.0, True, "180", -1])
def test_invalid_precision(invalid):
    with pytest.raises(ValueError):
        audit.counts([invalid])


def test_retract_and_deduplicate_across_pages():
    h = _case([_order(1, 179), _order(1, 179), _order(2, 180)], [_order(2, 181)])
    rows = audit._visible(tool_coach._arrivals(h, latest_only=False))
    assert (
        len(rows) == 1
        and rows[0][:2] == (1, "POST /cart/checkout")
        and rows[0][-1] == 179
    )


@pytest.mark.parametrize(
    "mutation", ["none", "number", "header", "sum", "threshold", "rounding"]
)
def test_two_claims_need_separate_thresholds(monkeypatch, mutation):
    routes = (
        "GET /",
        "GET /product",
        "GET /cart",
        "POST /cart/checkout",
        "POST /cart",
        "POST /setCurrency",
    )
    evidence = "12 分钟 frontend 日志：" + "，".join(
        route + " 4 次中 1 次(25%)" + ("≥100ms" if i == 0 else "")
        for i, route in enumerate(routes)
    )
    lines = (
        ["x"] * 15 + ["≥100ms", "x"] + [f"| {r} | 4 | **1（25%）** |" for r in routes]
    )
    lines += ["x", "合计 24 个请求里 6 个慢（25.0%）"]
    explains = "全部 >180ms 的尾部延迟：24 个请求中 6 个(25.0%)慢"
    if mutation == "number":
        lines[19] = lines[19].replace("**1", "**2")
    elif mutation == "header":
        lines[15] = ">100ms"
    elif mutation == "sum":
        lines[-1] = lines[-1].replace("6 个", "7 个")
    elif mutation == "threshold":
        explains = explains.replace(">180", "≥180")
    elif mutation == "rounding":
        evidence = evidence.replace("25%", "26%")
    report = {"root_causes": [{"evidence": [evidence], "explains": explains}]}
    monkeypatch.setattr(audit.cart_claim, "_report", lambda _: report)
    if mutation == "none":
        assert audit._summary("\n".join(lines))[1:] == (24, 6)
    else:
        with pytest.raises(ValueError):
            audit._summary("\n".join(lines))
