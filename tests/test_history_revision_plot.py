from xml.etree import ElementTree as et

import pytest

from scripts import history_revision_plot as plot

s = plot.score


def test_table():
    data = s.h.get(s.ROOT / "HISTORY_REVISIONS.json")
    chart = plot.render(data)
    assert chart == plot.FILE.read_text(encoding="utf8")
    texts = [
        x.text for x in et.fromstring(chart).findall("{http://www.w3.org/2000/svg}text")
    ]
    assert sum(x in ("转附记", "误移", "仍在表", "保留") for x in texts) == 19 * 9
    assert texts.count("误移") == 4
    assert texts.count("广告缩容后等待") == 2
    assert texts.count("购物车 CPU") == 2


def test_public_scores():
    data = s.h.get(s.ROOT / "HISTORY_REVISIONS.json")
    results = s.summarize(data)
    assert results["cost"]["edit"]["valid"] == 68 and len(data["grade"]) == 94
    for r in ("1", "2"):
        for arm in ("A", "C", "D"):
            edit = results["edits"][arm + r]
            assert edit["history"] == 5
            assert edit["true"] == ([["09", 2]] if r == "1" else [])
        for read in results["reads"]:
            pair = read["contrasts"]["D" + r + "-C" + r]
            assert pair["gain"] == pair["loss"] == []
    data["edit"].pop("001")
    with pytest.raises(ValueError):
        s.summarize(data)
