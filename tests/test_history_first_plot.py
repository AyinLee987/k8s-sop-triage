import sys
from xml.etree import ElementTree as et

import pytest

from scripts import history_first_plot as plot


@pytest.fixture
def ledger(tmp_path):
    for name in ("HISTORY_SCREEN.json", "HANDOFF_ROUTES.csv"):
        (tmp_path / name).write_bytes((plot.ROOT / name).read_bytes())
    records = {}
    for key, (slot, arm, r) in plot.score.task.design().items():
        row = {"issue": "", "usage": [2, 1, 0], "alerts": []}
        records[key] = row
        if slot not in plot.score.TARGET:
            continue
        event, index = plot.score.TARGET[slot]
        if arm in ("body", "both") and slot in plot.score.ref.FIRST and r == 1:
            start = plot.score.ref.FIRST[slot][0]
            row["alerts"].append(["body", 0, [start, start + 20], event])
        if arm in ("list", "both"):
            row["alerts"].append(["list", index, [1, 8, 20], event])
        if (slot, arm, r) == ("02", "body", 1):
            row["alerts"].append(["body", 0, [1, 20], event])
        if (slot, arm, r) == ("13", "body", 2):
            row["alerts"].append(["body", 0, [1, 20], event])
        if (slot, arm, r) == ("12", "body", 2):
            row.update(issue="exit", usage=None, alerts=[])
    plot.score.h.put(tmp_path / "HISTORY_FIRST.json", dict(reversed(records.items())))
    return tmp_path


def test_distinguish_empty_delayed_wrong_and_unavailable(ledger):
    svg = et.fromstring(plot.render(ledger))
    labels = [n.text for n in svg.findall("{*}rect/{*}title")]
    assert len(labels) == len(set(labels)) == 56
    assert sum(t.endswith("不可见") for t in labels) == 8
    assert "FV08 Astra　广告缩容后等待　只读正文　第1遍　命中" in labels
    assert "FV08 Sol　广告缩容后等待　只读正文　第2遍　未报" in labels
    assert "FV08 Astra　广告缩容后等待　只读清单　第2遍　报晚" in labels
    assert "FV08 Astra　广告缩容后等待　分开读再合并　第2遍　缺答" in labels
    assert "FV01 Sol　目录切换时出错　只读正文　第2遍　偏离" in labels
    assert "FL07 Sol　购物车连接超时　只读正文　第1遍　不可见" in labels


def test_first_position_and_first_alert_are_different(ledger):
    svg = et.fromstring(plot.render(ledger))
    rows = {
        y: [
            t.text
            for t in svg.findall("{*}text")
            if t.get("y") == y and t.get("text-anchor") == "middle"
        ]
        for y in ("495", "534")
    }
    assert rows["495"] == ["3/3", "0/3", "4/7", "4/7", "7/7", "4/7", "7/7", "4/7"]
    assert rows["534"] == ["3/3", "0/3", "4/7", "4/7", "7/7", "4/7", "6/7", "4/7"]


def test_check_reads_current_public_ledger(ledger, monkeypatch):
    target = ledger / "fixture.txt"
    monkeypatch.setattr(plot, "ROOT", ledger)
    monkeypatch.setattr(plot, "FILE", target)
    monkeypatch.setattr(sys, "argv", ["chart", "--check"])
    target.write_text(plot.render(ledger), encoding="utf8")
    plot.main()
    target.write_text("stale", encoding="utf8")
    with pytest.raises(ValueError):
        plot.main()
