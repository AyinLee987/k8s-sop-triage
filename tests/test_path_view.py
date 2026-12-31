import json
from types import SimpleNamespace

import pytest

from scripts import path_view as v


def test_render_has_one_safe_record_slot(monkeypatch):
    monkeypatch.setattr(
        v, "TEMPLATE", SimpleNamespace(read_text=lambda **kwargs: v.TOKEN)
    )
    data = {"q": "</script>"}
    raw = v.render(data)
    assert "<" not in raw and json.loads(raw) == data
    monkeypatch.setattr(
        v, "TEMPLATE", SimpleNamespace(read_text=lambda **kwargs: v.TOKEN * 2)
    )
    with pytest.raises(ValueError):
        v.render(data)


def test_all_aggregate_cases_and_unchanged_decisions():
    rows = v.frames()
    assert len(rows) == 90 and v.render(rows) == v.PAGE.read_text(encoding="utf8")
    assert all(
        len(r["decisions"]) == 5 and len(r["pairs"]) == 11 for r in rows.values()
    )
    assert rows["q049"]["suggestion"]["service"] == "emailservice"
    assert rows["q042"]["suggestion"]["service"] == "recommendationservice"
    assert rows["q042"]["target"]["service"] == "productcatalogservice"
    assert rows["q072"]["summary"] == []
    assert sum(x[3] == "gap" for r in rows.values() for x in r["pairs"]) == 96
    assert all(len(x) == 2 for r in rows.values() for x in r["decisions"].values())
