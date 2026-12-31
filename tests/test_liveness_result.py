import pytest

from scripts import liveness_result as m
from scripts import liveness_trace as ui


def test_separate_double_gate_and_global_harm():
    stats = {
        "advance": True,
        "double": {"gates": {"two_cases": True}},
        "single": {"passed": False},
    }
    gate = {"single_exploration": True}
    assert m.decision(stats, gate) == {"eligible_double": False, "advance": False}
    stats["single"]["passed"] = True
    assert m.decision(stats, gate)["advance"]
    stats["advance"] = False
    assert not m.decision(stats, gate)["advance"]


def test_replay_projects_only_the_sealed_rows():
    panels = m.public()
    assert len(panels) == 11
    cases = m.p.verified()
    assert all(m.h.digest(v) == cases[k]["probe"] for k, v in panels.items())
    failed = [r for p in panels.values() for r in p["rows"] if r["status"] == "failed"]
    assert failed and all(r["slow"] is None for r in failed)


def test_citation_is_checked_for_each_arm(monkeypatch):
    pages = {"q": {"usable": [1], "rows": 2, "available": True, "kinds": ["events"]}}
    info = {
        "q": {
            "rows": [
                {"service": "frontend", "status": "ok"},
                {"service": "cartservice", "status": "failed"},
            ]
        }
    }
    refs = [
        (("q", "C1"), {"refs": {"frontend": 101, "cartservice": 102}}),
        (("q", "B1"), {"refs": {"checkoutservice": 101}}),
        (("q", "A1"), {"refs": {"checkoutservice": 1}}),
    ]
    monkeypatch.setattr(m.p.intake.feedback, "marks", lambda _: refs)
    output = m.citations({"part": {}}, info, pages)["q"]
    assert output["C1"] == [
        ["frontend", 101, "duration"],
        ["cartservice", 102, "failure"],
    ]
    assert output["B1"] == [["checkoutservice", 101, "other_service"]]
    assert output["A1"] == [["checkoutservice", 1, "events"]]
    refs.append((("q", "A2"), {"refs": {"frontend": 101}}))
    with pytest.raises(ValueError):
        m.citations({"part": {}}, info, pages)


def test_render_data_only():
    doc = ui.render({"x": "</script>"})
    assert ui.TAG not in doc and doc.count("</script>") == 1
    assert "default-src 'none'" in doc


def test_archived_records_and_chart_are_reproducible():
    data = m.verified()
    assert data["cost"]["calls"] == 66
    info = ui.frames()
    assert len(info) == 11
    assert ui.DOC.read_text(encoding="utf8") == ui.render(info)
    assert not data["eligible_double"]
    for row in info.values():
        for code, vote in row["votes"].items():
            for name, n, kind in vote or ():
                assert name in m.p.inp.NAMES
                if n < m.p.PANEL:
                    assert kind == row["tools"][n - 1]
                else:
                    assert code[0] != "A"
                    source = row["rows"][n - m.p.PANEL]
                    assert source["号"] == n and (
                        (name != source["service"]) == (kind == "other_service")
                    )
                    if kind == "duration":
                        assert code[0] == "C" and type(source["慢次数"]) is int
