"""Check that every task contributes to the comparison and chart."""

from xml.etree import ElementTree

from scripts import checkout_phase_plot as chart


def test_comparison_map():
    cases = chart.task.examples(chart.task.archives())
    counts = chart.matrix(cases)
    assert sum(counts.values()) == 20
    assert counts["pre", "post"] == 4
    assert counts["post", "pre"] == 2
    assert counts["open", "pre"] == 4
    assert counts["post", "open"] == 2
    svg = chart.render(cases)
    elements = ElementTree.fromstring(svg)
    assert elements.tag.endswith("svg")
    assert "12 道判定改变" in svg and "未计入任何模型作答" in svg
    assert "−71 至 −5" in svg and "+141 至 +205" in svg
    assert chart.FILE.read_text(encoding="utf-8") == svg
