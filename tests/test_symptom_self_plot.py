"""The chart follows the public ledger and includes every known error, not only revisions."""

from xml.etree import ElementTree as et

from scripts import symptom_self_plot as plot


def test_all_labelled_outcomes_and_known_errors_are_shown():
    summary = plot.score.check()["scores"]["all"]
    rows = plot.score.h.get(plot.score.DOC)
    content = plot.chart(rows)
    assert content == plot.FILE.read_text(encoding="utf8")
    root = et.fromstring(content)
    tags = [t.text for t in root.findall("{http://www.w3.org/2000/svg}text")]
    assert tags.count("改对") == sum(v["counts"]["fixed"] for v in summary.values())
    assert tags.count("无效") == sum(
        v["first_on_errors"].get("invalid", 0) for v in summary.values()
    )
    assert sum(tags.count(tag) for tag in ("改对", "无效", "未改")) == 28
    assert tags.count("拒卡与页面慢无关") == 3 and tags.count("保留次因") == 4


def test_unavailable_never_counts_as_a_correction():
    assert plot.cell({"valid": False, "fixed": []}, 2)[0] == "无效"
    assert plot.cell({"valid": True, "fixed": []}, 2)[0] == "未改"
    assert plot.cell({"valid": True, "fixed": [2]}, 2)[0] == "改对"
