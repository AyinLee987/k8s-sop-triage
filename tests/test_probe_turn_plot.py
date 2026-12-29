from xml.etree import ElementTree as et

from scripts import probe_turn_plot as plot


def test_chart():
    raw = plot.s.h.get(plot.s.DOC)
    chart = plot.chart(raw)
    assert chart == plot.FILE.read_text(encoding="utf8")
    text = [
        n.text for n in et.fromstring(chart).findall("{http://www.w3.org/2000/svg}text")
    ]
    assert text.count("18 / 18") == 2
    assert text.count("1 / 18") == 2
    for state, total in (("hit", 38), ("miss", 3), ("control_lead", 6)):
        assert chart.count('fill="' + plot.STYLES[state][1] + '"') == total + 1
