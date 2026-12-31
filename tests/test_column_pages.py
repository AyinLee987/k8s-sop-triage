import json

import pytest

from scripts import column_pages as m


def test_zero_not_missing():
    fields = {"rev": None, "created": 0, "basis": "spec", "copies": 0, "limit": 0}
    line = m.render("frontend-[A]", fields)
    assert line == "frontend-[A]|-|0|spec|0|0"
    assert m.parse(line) == ("frontend-[A]", fields)
    with pytest.raises(ValueError):
        m.parse("frontend-[A]|1|-|unverified|0|0")


def test_no_skipping_long_rows_or_free_truncation_marker():
    head = "head"
    parts = ["first", "x" * 200, "last"]
    budget = len(head) + len(parts[0]) + len(m.SKIP) + 2
    assert m.pack(head, parts, budget) == ("head\nfirst\n" + m.SKIP, 1)
    assert m.pack(head, parts, budget - 1) == ("head\n" + m.SKIP, 0)
    assert m.pack(head, ["a", "b"], 8) == ("head\na\nb", 2)
    assert m.pack(head, parts, len(m.SKIP)) == (m.SKIP, 0)


def test_boundary_intersection_includes_even_one_character():
    doc = "z" * 1800
    view = m.inp.shorten(doc)
    assert m.intersects(view, doc, 799, 850)
    assert m.intersects(view, doc, 901, 1001)
    assert not m.intersects(view, doc, 800, 1000)


def test_partial_object_readback():
    name = "frontend-12345678"
    body = json.dumps(
        {"results": [{"name": name, "replicas": 1, "unused": "a" * 1700}, None]}
    )
    query = "replicas: .spec.replicas"
    label = m.source.Names().rename(name, name, False)
    edited = body.replace(name, label)
    a, b, _ = m.source.objects(body)[0]
    row = (0, a, b, body.index(name), len(name), "frontend")
    flags, stats = m.project(body, edited, query, [row])
    assert flags == {0: (False, True, 1, ["12345678", 1, None])}
    assert stats["budget"] == 1600 and stats["other"] == 1
    assert stats["omitted"] == {"C": 0, "D": 0, "E": 2}


def test_pinned_budgets_and_rollout_views():
    prior = m.source.verified()
    data = m.verified()
    pages = [p for r in data.values() for p in r["pages"]]
    assert len(pages) == 64 and sum(p["eligible"] for p in pages) == 591
    assert all(max(p["chars"].values()) <= p["budget"] <= 1600 for p in pages)
    for key, record in data.items():
        for kind in ("rs", "readings"):
            for old, new in zip(prior[key][kind], record[kind], strict=True):
                assert old[1:] == new[:2] and len(new) == 7
                assert all(
                    x is None or x == y for x, y in zip(new[:2], new[5:], strict=True)
                )
