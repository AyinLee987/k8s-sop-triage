"""R417 offline chart checks."""

import json

import pytest

from scripts import handoff_phase_view as view


def test_export_matches_whole_projection():
    html = view.DOC.read_text(encoding="utf8")
    assert html == view.render()
    assert "default-src 'none'" in html and " src=" not in html and "fetch(" not in html
    raw = html.split("const data=", 1)[1]
    points, stop = json.JSONDecoder().raw_decode(raw)
    assert raw[stop] == ";"
    assert points == view.project(view.result.verified())
    assert [len(points[n]) for n in ("5", "10")] == [15, 15]
    assert all(len(row["events"]) == 4 for rows in points.values() for row in rows)


def test_data_cannot_terminate_script_or_duplicate_slot():
    risk = {"id": "</script><b>"}
    payload = view.embed("__DATA__", risk)
    assert "<" not in payload and json.loads(payload) == risk
    for template in ["", "__DATA____DATA__"]:
        with pytest.raises(ValueError):
            view.embed(template, risk)
