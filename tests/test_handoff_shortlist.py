import csv

import pytest

from scripts import handoff_shortlist as s


def record():
    return {
        "case": "FL03-r1",
        "original": "cartservice",
        "check": "cartservice|redis-cart",
        "confirm": "",
        "actionable": "1",
    }


def test_distinct_destinations_and_separate_status():
    r = record()
    assert s.routes(r, "carry", 2) == [
        ("cartservice", "original"),
        ("redis-cart", "check"),
    ]
    assert s.state(r, "plus", 1)["wrong_first"] == 1
    assert s.state(r, "carry", 2)["recovered"] == 1
    assert s.state(r, "check", 2)["relevant"] == 1
    assert s.state(r, "confirm", 1)["empty"] == 1
    with pytest.raises(ValueError):
        s.routes(r, "check", 3)


def test_no_new_information_for_same_destination():
    r = record() | {"original": "redis-cart", "actionable": "0"}
    assert s.state(r, "check", 2)["hit"] == 1
    assert s.state(r, "check", 2)["relevant"] == 0
    assert s.state(r, "carry", 2)["assessed"] == 0
    assert s.state(r, "check", 1)["lost"] == 1


def test_declined_payment_preempts_catalog():
    r = record() | {
        "case": "FL09-r2",
        "original": "productcatalogservice|paymentservice",
        "confirm": "paymentservice",
        "check": "productcatalogservice|currencyservice",
    }
    assert s.state(r, "plus", 1)["hit"] == 0
    assert s.state(r, "plus", 2)["hit"] == s.state(r, "check", 1)["hit"] == 1
    assert s.state(r, "carry", 2)["non_target"] == 1


def test_match_only_first_original_object():
    assert s.original(
        {
            "root_causes": [
                {"object": "boutique/Pod/currencyservice-abc (paymentservice)"}
            ]
        }
    ) == ["currencyservice"]
    with pytest.raises(ValueError):
        s.original({"root_causes": [{"object": "ambiguous"}]})


def test_published_routing_slots():
    with s.PAPER.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    counts = s.totals(rows)
    assert len(counts) == 20
    for (_, k, _), r in counts.items():
        assert r["n"] == 42
        assert r["hit"] + r["non_target"] == r["slots"] <= k * 42
        assert r["relevant"] <= r["assessed"] <= r["hit"]
        assert r["empty"] + r["hit"] <= 42
    with pytest.raises(ValueError):
        s.totals(rows[:-1])
    rows[0]["case"] = "bad"
    with pytest.raises(ValueError):
        s.totals(rows)


def test_private_csv_tied_to_blind_order(tmp_path, monkeypatch):
    tasks = [(2, {"service": "b"}), (1, {"service": "a"})]
    entries = [{"id": 1}, {"id": 2}]
    monkeypatch.setattr(s, "collect", lambda path: (entries, tasks))
    s.pack(tmp_path, tasks, False)
    path = tmp_path / "read.csv"
    path.write_text("1,0,unknown\n2,1,address\n", encoding="utf-8-sig")
    rows = list(s.replay(tmp_path))
    assert [r["actionable"] for r in rows] == ["1", "0"]
    path.write_text("2,0,first\n1,1,second\n", encoding="utf8")
    with pytest.raises(ValueError):
        list(s.replay(tmp_path))
