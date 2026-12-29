from xml.etree import ElementTree as et

from scripts import history_payment_plot as p


def test_missing_does_not_mean_disagreement():
    assert p.lookup("001", {}, 1) == "absent"
    assert p.lookup("001", {"001": {"marks": None}}, 1) == "invalid"


def test_chart_matches_proposals():
    obj = p.score.h.get(p.score.DOC)
    text = p.chart(obj)
    assert p.FILE.read_text(encoding="utf8") == text
    svg = et.fromstring(text)
    labels = [e.text for e in svg.findall("{http://www.w3.org/2000/svg}text")]
    for action in ("keep", "verify", "withdraw"):
        total = sum(
            act == action
            for k, (s, _, _) in p.score.t.plan().items()
            if k in obj["results"]
            for n, (act, _) in enumerate(obj["results"][k]["marks"] or [], 1)
            if p.score.name(s, n) != "shipping"
        )
        assert labels.count(p.STYLES[action][0]) == total
    assert labels.count("精确定位") == sum(
        bool(row["hit"]) for row in p.score.evaluate(obj)[1].values()
    )
