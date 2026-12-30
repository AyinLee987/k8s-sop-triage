"""R287. The figure must not hide a slow control or invent a grade."""

from xml.etree import ElementTree as ET

import pytest

from scripts import ticket_probe_plot as p


def rows():
    valid = [
        {
            "service": k,
            "status": "ok",
            "success": 18,
            "failed": 0,
            "unknown": 0,
            "slow": int(k == "redis-cart"),
        }
        for k in [*p.SERVICES, *(str(i) for i in range(6))]
    ]
    return valid + [{"status": "no_probe"} for _ in range(5)]


def test_keep_denominators_and_nonsuccess_states():
    values, total = p.measured(rows())
    assert total == 198 and values[3] == (1, 18)
    x = rows()
    x[5]["slow"] = 1
    with pytest.raises(ValueError):
        p.measured(x)
    y = rows()
    y[1]["failed"] = 1
    with pytest.raises(ValueError):
        p.measured(y)
    z = rows()
    z[1]["status"] = "short"
    with pytest.raises(ValueError):
        p.measured(z)


def test_separate_unanimous_from_split_and_missing():
    cases = {k: {"probe": {"rows": rows()}} for k in p.TICKETS}
    states = {
        k: {name: {"v4": v} for name, v in zip(p.NAMES, p.STATES, strict=True)}
        for k in p.TICKETS
    }
    svg = p.render({"cases": cases, "summary": {"cases": states}})
    text = [s.text for s in ET.fromstring(svg).iter("{http://www.w3.org/2000/svg}text")]
    assert all(
        text.count(word) == 5 for word in ("1/18", "通过", "未过", "分歧", "缺判")
    )
    assert text.count("0/18") == 20
    assert any("990 次成功" in t for t in text)


def test_figure_displays_the_frozen_paired_scores():
    data = p.archive.check()
    assert p.render(data) == p.SVG.read_text(encoding="utf8")
    result = data["summary"]
    assert [result["totals"][k]["v4"] for k in p.NAMES] == [2, 2, 2, 4]
    assert result["C_vs"]["B"]["endpoint_from_unresolved"] == ["FL04", "FL03"]
    assert not result["C_vs"]["B"]["endpoint_from_wrong"]
    assert all(
        v["marks"]["located"] and v["marks"]["refs"] is not None
        for v in data["review"].values()
    )
    assert len(data["review"]) == 30 and len(data["grade"]) == 70
