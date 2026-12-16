"""Typed excerpts keep original positions and pseudonymous joins while discarding free text."""

import json
from copy import deepcopy

import pytest
from test_currency_draft import bound
from test_currency_timing import HOME_ID, ORDER_ID, PRIVATE, example

from triage import currency_pages as pages


@pytest.mark.parametrize("reverse", [False, True])
def test_visible_page_order_and_session_retained(reverse):
    raw = bound(reverse=reverse)
    before = deepcopy(raw)
    data = pages.project(raw)
    assert raw == before
    f, c, m = (data["pages"][name]["entries"] for name in ("F", "C", "M"))
    for key, rows in zip(("F", "C", "M"), [f, c, m], strict=True):
        assert [r[0] for r in rows] == [key + str(i + 1) for i in range(len(rows))]
        assert all(len(row) == len(data["columns"][key]) for row in rows)
    assert [len(f), len(c), len(m)] == [7, 3, 9]
    assert f[0] == ["F1", 0, "start", "order", "R1", "S1"]
    assert f[3][-2:] == f[0][-2:]
    assert f[-1][-2:] == f[-3][-2:] == ["R2", "S2"]
    assert c[0][-1] == f[0][-1] and c[1][-1] is None
    assert m[-1][-1] == "converted" and m[4][-1] == "list"
    assert data["claims"]["home"] == {
        "request": "R2",
        "starts": 1007,
        "list_at": 1220,
        "after_ms": 213,
        "ends": 1225,
    }
    assert data["claims"]["gap"] == {"conversions": [5, 215], "gap_ms": 210, "place": 1, "paid": 217}
    encoded = json.dumps(data)
    for value in (
        HOME_ID[:8],
        ORDER_ID[:8],
        PRIVATE,
        "private",
        "@",
        "2027-02",
        "transaction",
        "Getting supported",
        "matches",
    ):
        assert value not in encoded


def test_unclocked_frontend_marker_never_becomes_a_clock(monkeypatch):
    raw = bound()
    original = pages._source

    def shifted(*args):
        sources = original(*args)
        n, skipped, rows = sources["frontend"]
        sources["frontend"] = (n + 1, skipped, {k + (k > 1): v for k, v in rows.items()})
        return sources

    monkeypatch.setattr(pages, "_source", shifted)
    rows = pages.project(raw)["pages"]["F"]["entries"]
    assert rows[1] == ["F2", None, "unclocked", None, None, None]
    assert rows[-1] == ["F8", 1225, "end", "home", "R2", "S2"]


@pytest.mark.parametrize("name", ["checkout", "currency"])
def test_no_gap_filling_outside_frontend(name, monkeypatch):
    original = pages._source

    def altered(*args):
        sources = original(*args)
        sources[name][2].pop(1)
        return sources

    monkeypatch.setattr(pages, "_source", altered)
    with pytest.raises(ValueError):
        pages.project(bound())


@pytest.mark.parametrize("bad", [None, "", False, 1, [], {}, " x"])
def test_fail_on_bad_identity(bad):
    with pytest.raises(ValueError):
        pages._alias({}, bad, "R")


def test_no_fallback_to_unverified_messages():
    assert pages.project(example()) is None
