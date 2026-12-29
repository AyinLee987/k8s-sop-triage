from xml.etree import ElementTree as et

import pytest

from scripts import history_quota_plot as p

score = p.score


def records():
    return score.h.get(p.FILE.with_suffix(".json"))


def test_published_table():
    data = records()
    out = p.chart(data)
    assert out == p.FILE.read_text(encoding="utf8")
    texts = [
        z.text for z in et.fromstring(out).findall("{http://www.w3.org/2000/svg}text")
    ]
    assert sum(t in ("待核", "移出", "保留", "误移", "漏报") for t in texts) == 18 * 8
    assert texts.count("购物车限流") == 1
    assert texts.count("前端限流") == 4
    stats = score.summary(data)
    held = sum(
        len(k["held"]) for split in ("formal", "pilot") for k in stats[split]["old"]
    )
    assert texts.count("待核") == held == 2
    for a in ("M", "V"):
        for split in ("formal", "pilot"):
            first, second = stats[split][a]
            assert first == second and not first["true"] and not first["missing"]
            assert len(first["early"]) == stats[split]["early"]
    assert stats["formal"]["V"][0]["all"] == ["FL04-r2.2", "FL10-r3.2"]
    assert "FV08-r2.3" not in stats["pilot"]["V"][0]["all"]
    assert "FV08-r2.3" in stats["pilot"]["M"][0]["all"]


def test_missing_response_is_not_displayed_as_a_valid_decision():
    data = records()
    data["001"] = {"issue": "exit", "usage": None, "marks": None}
    with pytest.raises(ValueError):
        p.chart(data)
