from copy import deepcopy

import pytest

from scripts import exclusion_line_eval as audit
from scripts import exclusion_line_lookup as lookup


def test_generic_suffixes():
    assert lookup.aliases({"abcdservice", "abcd", "aservice", "priceservice"}) == {
        "price": "priceservice"
    }
    assert "productcatalogservice" not in lookup.names("productcatalog")
    assert lookup.names("productcatalog / ad", True) == {
        "productcatalogservice",
        "adservice",
    }
    assert lookup.names("redis-cart", True) == {"redis-cart"}
    assert lookup.names("my-productcatalog productcatalog_more", True) == set()
    assert lookup.names("CheckoutService-7d5f") == {"checkoutservice"}


def test_parse_and_dedup():
    raw = '   frontend here\n\n card\n```json\n{"not_causes":[{"object":"frontend","why":"example"}]}\n```'
    status, groups, lines = lookup.read({"8": raw, "1": "   frontend here  "})
    assert status == "complete" and len(groups) == len(lines) == 1
    assert (lines[0].turn, lines[0].start) == (1, 3)
    assert lookup.read({"8": raw + "\nafter"}) == ("nonfinal", [], [])
    assert lookup.read({"8": raw.replace("example", '"')})[0] == "malformed"


def test_order_and_score():
    report = {
        "7": 'frontend request ok\nfrontend no issue\nfrontend cartservice\nfrontend cache\n```json\n{"not_causes":[]}\n```'
    }
    lines = lookup.read(report)[2]
    query = {"object": "frontend cartservice", "why": "frontend cache"}
    assert [c[0] for c in lookup.retrieve(query, lines, "A")] == lines[:3]
    assert [c[0] for c in lookup.retrieve(query, lines, "C")][:2] == [
        lines[2],
        lines[3],
    ]
    assert not lookup.retrieve({"object": "not-in-list", "why": "frontend"}, lines, "A")
    with pytest.raises(ValueError):
        lookup.retrieve(query, lines, "D")


def test_blind_maps():
    a = {
        "same": [1],
        "name": [],
        "unsure": [],
        "basis": "example",
        "services": {"1": ["frontend"]},
    }
    audit.validate(a, [{}])
    assert audit.join([a, a], 1)["agreed"] == ["frontend"]
    assert audit.join([a, {**a, "services": {"1": ["cartservice"]}}], 1)["agreed"] == []
    with pytest.raises(ValueError):
        audit.validate({**a, "name": [1]}, [{}])


def test_locked_replay():
    rows = audit.h.get(audit.OUTPUT)
    report = audit.summary(rows)
    assert report["A"]["hits"] == report["B"]["hits"] == []
    assert report["C"]["hits"] == [4, 12, 14, 17, 19]
    assert report["C"]["catalog"] == 1 and report["C"]["median"] == 15.5
    assert not report["BC"]["keep"]
    with pytest.raises(ValueError):
        audit.summary(rows[:-1])
    with pytest.raises(ValueError):
        audit.summary(rows[::-1])
    with pytest.raises(ValueError):
        audit.summary([{**rows[0], "status": "nonfinal"}, *rows[1:]])


def test_same_sentence_but_wrong_target():
    rows = deepcopy(audit.h.get(audit.OUTPUT))
    rows[11]["groups"][5]["C"][0][3].remove("productcatalogservice")
    assert 12 not in audit.summary(rows)["C"]["hits"]
    rows[11]["groups"][5]["C"][0][3].append("not_a_service")
    with pytest.raises(ValueError):
        audit.summary(rows)
