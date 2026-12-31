import json
from types import SimpleNamespace

import pytest

from scripts import rpc_view as v


def test_safe_single_placeholder(monkeypatch):
    monkeypatch.setattr(v, "TEMPLATE", SimpleNamespace(read_text=lambda **kw: v.TOKEN))
    obj = {"k": "</script>"}
    html = v.render(obj)
    assert "<" not in html and json.loads(html) == obj
    monkeypatch.setattr(
        v, "TEMPLATE", SimpleNamespace(read_text=lambda **kw: v.TOKEN * 2)
    )
    with pytest.raises(ValueError):
        v.render(obj)


def test_only_decision_fields_are_shown():
    assert v.pack(None) is None
    assert v.pack(
        {"service": "cart", "dispatch": "hold", "sha": "private", "evidence": "text"}
    ) == ["cart", "hold"]


def test_all_code_and_infra_records_match_published_page():
    code, infra = v.code(), v.infra()
    assert len(code) == 30 and len(infra) == 90
    for q in code.values():
        assert len(q["answers"]) == 6 and len(q["logs"]) == 10
        assert len(q["trace"]) == len(q["aliases"]) == 20
        assert len(set(q["aliases"])) == len({r[1] for r in q["trace"]})
    assert code["u001"]["trace"][0][3] == [1813, 1772, 0]
    assert code["u001"]["logs"]["frontend"][1] == [12029, 1770]
    assert all(len(q["answers"]) == 4 and len(q["trace"]) == 20 for q in infra.values())
    assert infra["q001"]["trace"][0][3] == [3712, 0, 633.04]
    assert infra["q001"]["target"] == "productcatalogservice"
    assert (
        infra["q049"]["target"] == infra["q049"]["truth"]["service"] == "emailservice"
    )
    assert sum(q["target"] is None for q in infra.values()) == 22
    assert v.render({**code, **infra}) == v.PAGE.read_text(encoding="utf8")
