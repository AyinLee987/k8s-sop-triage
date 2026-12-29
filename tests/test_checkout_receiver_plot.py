"""Synthetic tests for the R166 SVG. No cluster or archived observations."""

from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414

from scripts import checkout_receiver_plot as plot


def labels(chart, group):
    entry = chart.find(f"{{*}}g[@id='{group}']")
    return [item.text for item in entry.findall("{*}text")]


def test_mirrored_windows_and_rules(source):
    original = deepcopy(source)
    svg = plot.render(source)
    assert source == original and plot.render(source) == svg
    page = ET.fromstring(svg)
    assert "616 次存活探测" in svg  # 11 windows x 8 physical probes x 7 counts
    assert "100 ms 阈值命中结算入口 0/4 次，25 ms 命中 4/4 次" in svg
    assert len(page.findall(".//{*}circle")) == 11
    assert len(page.findall("{*}path")) == 1
    assert labels(page, "window-1") == ["01", "无", "20.0", "210.0", "—", "—"]
    for i in range(1, 6):
        assert labels(page, f"window-{i}")[1:] == labels(page, f"window-{12 - i}")[1:]
    assert labels(page, "window-2") == [
        "02",
        "A 路结算",
        "210.0",
        "210.0",
        "0/7",
        "7/7",
    ]
    assert labels(page, "window-3") == ["03", "B 路结算", "20.0", "210.0", "0/7", "7/7"]
    assert (
        labels(page, "window-4")[-2:] == labels(page, "window-5")[-2:] == ["7/7", "7/7"]
    )
    assert labels(page, "six_25")[1:] == ["10/10", "4/4", "0/12"]
    for policy in ("five_100", "five_25", "six_100"):
        assert labels(page, policy)[1:] == ["6/10", "0/4", "0/12"]


def test_real_scores_used_even_if_rule_fails(source):
    for item in source["windows"]:
        for frame in ("before", "after"):
            values = item[frame]["values"]
            # Fast A checkout, slow B catalog throughout. B has seven controls.
            a, b = values["L"], values["B"]
            a.update(le25=a["count"], total=a["count"] * 0.010)
            b.update(le25=0, le=0, total=b["count"] * 0.150)
    page = ET.fromstring(plot.render(source))
    assert "25 ms 命中 0/4 次" in page.find("{*}title").text
    assert labels(page, "window-2")[-2:] == ["0/7", "0/7"]
    assert labels(page, "window-3")[-2:] == ["0/7", "7/7"]
    assert labels(page, "six_25")[1:] == ["4/10", "0/4", "7/12"]


def test_chart_requires_complete_data(source):
    source["windows"].pop()
    with pytest.raises(ValueError):
        plot.render(source)


def test_cli_stdout_and_check(source, monkeypatch, capsys):
    monkeypatch.setattr(plot.study.timing, "read", lambda path: source)
    monkeypatch.setattr("sys.argv", ["plot", "--stdout"])
    plot.main()
    expected = plot.render(source)
    assert capsys.readouterr().out == expected
    monkeypatch.setattr("sys.argv", ["plot", "--check", "docs/CHECKOUT_RECEIVER.svg"])
    monkeypatch.setattr(plot.Path, "is_file", lambda path: True)
    monkeypatch.setattr(plot.Path, "read_text", lambda path, encoding: expected)
    plot.main()
    monkeypatch.setattr(plot.Path, "read_text", lambda path, encoding: "old")
    with pytest.raises(SystemExit, match="out of date"):
        plot.main()
