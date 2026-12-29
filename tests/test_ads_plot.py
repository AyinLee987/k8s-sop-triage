from xml.etree import ElementTree as et

import pytest
from test_ads_replay import records

from scripts import ads_plot as plot


def labels(svg, x):
    return [node.text for node in svg.findall(f".//{{*}}text[@x='{x}']")]


def test_chart_shows_content_change_by_route_and_one_p95_scale():
    data = records()
    for r in data:
        for pair in r["pairs"][732:]:
            for row in pair:
                row[5] = 200
    text = plot.render(data)
    assert plot.render(data) == text
    svg = et.fromstring(text)
    assert "1,400/1,400 次 HTTP 200 且主内容标记齐全" in text
    assert labels(svg, 263) == ["0/60", "0/60", "60/60", "60/60"] * 2
    assert labels(svg, 383) == ["0/83", "0/83", "0/83", "83/83"] * 2
    assert labels(svg, 1006) == ["200"] * 8
    # Both sides can slow down without changing the paired contrast.
    assert labels(svg, 1119)[2:] == ["0"] * 4
    assert text.count("没有页面在两轮都达到") == 2
    assert "不能据此排除共同影响" in text
    bars = [
        r
        for r in svg.findall(".//{*}rect")
        if r.get("height") == "12" and r.get("fill") in plot.SIDES.values()
    ]
    assert len(bars) == 24
    assert [float(b.get("width")) for b in bars[:3]] == [5.3, 5.3, 106]


def test_pair_difference_uses_target_sign_baseline_and_two_rounds():
    data = records()
    for index, r in enumerate(data):
        for pair in r["pairs"][1:120:2]:
            pair[index][5] = 19
        for pair in r["pairs"][733::2]:
            pair[index][5] = 190 if index == 0 else 43
            pair[index][4] = index == 1
    svg = et.fromstring(plot.render(data))
    assert labels(svg, 1119)[2:] == ["0", "+171", "0", "+24"]
    assert "未在两轮同时达到" in labels(svg, 227)
    assert "没有页面在两轮都达到" in labels(svg, 620)
    for pair in data[1]["pairs"][733::2]:
        pair[1][5] = 44
    text = plot.render(data)
    assert "商品页两轮均达到" in labels(et.fromstring(text), 620)
    assert "没有页面在两轮都达到" in labels(et.fromstring(text), 1012)


def test_refuse_incomplete_or_unusable_comparison():
    data = records()
    data[1]["pairs"][733][0][4] = False
    with pytest.raises(ValueError):
        plot.render(data)
    data = records()
    data[0]["pairs"].pop()
    with pytest.raises(ValueError):
        plot.render(data)
