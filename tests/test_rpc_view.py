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


def test_focus_keeps_the_two_questions_distinct():
    reply = {
        "pick": "cart",
        "wrong": "both",
        "approve": "no",
        "sha": "hidden",
        "evidence": "hidden",
    }
    shared = {"wrong": "both", "approve": "no"}
    assert v.focus_fields("I", reply) == dict(inspect="cart", source=None, **shared)
    assert v.focus_fields("C", reply) == dict(inspect=None, source="cart", **shared)
    assert v.focus_fields("D", dict(reply, inspect="catalog")) == dict(
        inspect="catalog", source="cart", **shared
    )
    assert v.focus_fields("D", None) is None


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
    assert infra["q049"]["initial"] == ["redis", "hold"]
    assert all(
        x == ["checkoutservice", "send"] for x in infra["q049"]["answers"].values()
    )
    assert (
        infra["q049"]["target"] == infra["q049"]["truth"]["service"] == "emailservice"
    )
    assert sum(q["target"] is None for q in infra.values()) == 22
    assert infra["q037"]["outside"] == [[900, 0], [635, 7]]
    assert infra["q044"]["outside"] is None
    for row in code.values():
        assert {x["order"] for x in row["focus"].values()} == {"inspect", "cause"}
        for group in row["focus"].values():
            assert set(group) == {"order", "I", "C", "D"}
            for arm in "ICD":
                if group[arm]:
                    assert (group[arm]["source"] is None) == (arm == "I")
                    assert (group[arm]["inspect"] is None) == (arm == "C")
        assert set(row["checks"]) == {"T", "M"}
        for mode in row["checks"].values():
            assert set(mode) == {"A", "G", "S"}
            for item in mode.values():
                if item is not None:
                    assert len(item) == 2 and item[0] in v.witness.s.STEPS
                    assert item[1] in ("yes", "no")
    assert v.render({**code, **infra}) == v.PAGE.read_text(encoding="utf8")
