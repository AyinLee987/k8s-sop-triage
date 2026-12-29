"""The published plot must include all successful operations, with no invalid windows."""

from xml.etree import ElementTree

import pytest

from scripts import cart_limit_plot as plot


def test_figure_uses_the_complete_sample():
    rows = plot.study.h.get(plot.study.FILE)
    calculated = plot.study.replay(rows)
    content = plot.render(rows)
    assert content == plot.FILE.read_text(encoding="utf8")
    svg = ElementTree.fromstring(content)
    points = svg.findall("{*}circle")
    assert len([p for p in points if p.get("fill-opacity")]) == 257
    assert len([p for p in points if p.get("stroke-width")]) == 9
    assert "256 次完整操作" in content
    for pair in calculated["pairs"]:
        for shift in pair["elapsed_ns"]:
            assert f"{shift / plot.MS:+.1f}" in content


def test_do_not_plot_around_missing_recommendations():
    rows = plot.study.h.get(plot.study.FILE)
    rows[0]["rows"][0]["recommendations"] = False
    with pytest.raises(ValueError):
        plot.render(rows)
