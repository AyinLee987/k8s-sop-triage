import sys
from xml.etree import ElementTree as et

import pytest

from scripts import history_form_plot as plot


def fixture_rows():
    rows = {}
    for key, (slot, arm, _) in plot.scoring.design().items():
        tag = (
            {"base": "H", "notes": "W", "history": "M", "scope": "D"}[arm]
            if slot in plot.scoring.links.REVEAL
            else "-"
        )
        rows[key] = {
            "status": "",
            "cost": [100, 40, 60],
            "placement": tag,
            "causes": "A"
            + ("H" if tag == "H" else "")
            + ("U" if slot in plot.scoring.CPU else ""),
        }
    return rows


def test_pairing_is_by_case_author_and_pass_not_input_order():
    rows = fixture_rows()
    chart = plot.render(rows)
    assert plot.render(dict(reversed(rows.items()))) == chart
    svg = et.fromstring(chart)
    assert svg.get("viewBox") == "0 0 1240 820"
    tiles = [n.text for n in svg.findall("{*}rect/{*}title")]
    assert len(tiles) == len(set(tiles)) == 56
    assert "FV08 Astra　广告缩容后等待　C  历史影响栏　第1遍　另记完整" in tiles
    assert "FV08 Sol　广告缩容后等待　A  原格式　第2遍　仍列根因" in tiles
    labels = [n.text for n in svg.findall("{*}text")]
    for key in plot.scoring.STATES:
        assert labels.count(plot.TILES[key][0]) == 14
    assert labels.count("7/7") == 2
    assert labels.count("12/12") == labels.count("6/6") == 8


def test_failed_form_and_new_cause_are_separate_from_dropped_history():
    rows = fixture_rows()
    for key, (slot, arm, rep) in plot.scoring.design().items():
        if (slot, arm, rep) == ("22", "history", 2):
            rows[key].update(status="exit", causes=None, placement=None, cost=None)
        if (slot, arm, rep) == ("09", "history", 2):
            rows[key].update(causes="AN")
    svg = et.fromstring(plot.render(rows))
    tiles = [n.text for n in svg.findall("{*}rect/{*}title")]
    assert "FL04 Sol　购物车连接被拒　C  历史影响栏　第2遍　无有效稿" in tiles
    column = [n.text for n in svg.findall("{*}text") if n.get("x") == "931"]
    assert column[-5:] == ["6/7", "11/12", "4/6", "1", "1"]


def test_unassigned_draw_cannot_render():
    rows = fixture_rows()
    rows.pop("01")
    with pytest.raises(ValueError):
        plot.render(rows)


def test_cli_creates_only_once_and_checks_freshness(tmp_path, monkeypatch):
    (tmp_path / "HISTORY_SCREEN.json").write_bytes(
        (plot.ROOT / "HISTORY_SCREEN.json").read_bytes()
    )
    plot.scoring.h.put(tmp_path / "HISTORY_FORM.json", fixture_rows())
    path = tmp_path / "test.svg"
    monkeypatch.setattr(plot, "ROOT", tmp_path)
    monkeypatch.setattr(plot, "FILE", path)
    monkeypatch.setattr(sys, "argv", ["plot"])
    plot.main()
    with pytest.raises(FileExistsError):
        plot.main()
    monkeypatch.setattr(sys, "argv", ["plot", "--check"])
    plot.main()
    path.write_text("stale", encoding="utf8")
    with pytest.raises(ValueError):
        plot.main()
