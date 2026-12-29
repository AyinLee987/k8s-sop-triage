import sys
from xml.etree import ElementTree as et

import pytest

from scripts import checkout_ceiling_plot as plot


def test_example_keeps_saturated_denominators_but_shows_the_second_bucket():
    data = plot.study.analyze()
    chart = plot.render(data)
    assert plot.render(data) == chart
    svg = et.fromstring(chart)
    assert "196 增至 421 毫秒" in svg.find("{*}title").text
    assert "3 批共 840 笔订单" in chart
    assert "未评估 Agent 准确率" in chart
    assert "26 个对照中各规则均无误报" in chart
    assert "两路都报 2 窗，只报一路 10 窗，两路都漏 0 窗" in chart
    labels = [n.text for n in svg.findall("{*}text")]
    assert [s for s in labels if s.endswith("/12")] == [
        "12/12",
        "0/12",
        "12/12",
        "12/12",
    ]
    assert "196.1 毫秒" in labels and "420.6 毫秒" in labels
    counts = [s for s in labels if s.endswith("/38")]
    assert counts == [
        "22/38",
        "22/38",
        "26/38",
        "6/38",
        "38/38",
        "28/38",
        "38/38",
        "15/38",
    ]
    bars = [
        r
        for r in svg.findall("{*}rect")
        if r.get("height") == "16"
        and r.get("x") in ("357", "798")
        and r.get("fill") != plot.GRID
    ]
    for bar, count in zip(bars, counts, strict=True):
        assert float(bar.get("width")) == round(293 * int(count.split("/")[0]) / 38, 3)


def test_chart_rejects_missing_run_or_disagreement_with_saved_score():
    data = plot.study.analyze()
    with pytest.raises(ValueError):
        plot.render({"169": data["169"]})
    data["151"]["rows"].pop()
    with pytest.raises(ValueError):
        plot.render(data)


def test_result_changes_move_the_bars_and_flag_false_alarms():
    data = plot.study.analyze()
    run = data["166"]
    run["rows"][0]["predicted"]["own"]["1"]["either"] = "B"
    run["score"] = plot.study.describe(run["rows"])
    chart = plot.render(data)
    assert "37/38" in chart and "最多误报 1 个" in chart


def test_cli_checks_exact_output_and_does_not_overwrite(tmp_path, monkeypatch):
    dest = tmp_path / "checkout.svg"
    monkeypatch.setattr(plot, "FILE", dest)
    monkeypatch.setattr(sys, "argv", ["plot"])
    plot.main()
    with pytest.raises(FileExistsError):
        plot.main()
    monkeypatch.setattr(sys, "argv", ["plot", "--check"])
    plot.main()
    dest.write_text("stale", encoding="utf8")
    with pytest.raises(ValueError):
        plot.main()
