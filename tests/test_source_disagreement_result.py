"""R401. Verify that the archived score can be rebuilt from visible rankings."""

import pytest

from scripts import source_disagreement_result as r


@pytest.fixture(scope="module")
def packet():
    return r.verified(), r.t.verified()


def test_one_opposite_pair(packet):
    d, items = packet
    m = d["plans"]["std-top"]
    assert not d["passed"] and len(items) == 90
    assert (
        m["pairs"]
        == m["same_fault"]
        == [
            {
                "direction": "recommendationservice>productcatalogservice",
                "metric": "q001",
                "trace": "q082",
            }
        ]
    )
    assert {k: len(a["pairs"]) for k, a in d["plans"].items()} == {
        "std-top": 1,
        "std-duo": 4,
        "raw-top": 0,
        "drop-top": 1,
    }
    assert len(m["states"]["missing"]) == 22
    assert m["states"]["agree_wrong"] == ["q015"]
    assert m["states"]["both_wrong"] == ["q033", "q047"]


def test_unmapped_keeps_metric_for_secondary_total(packet):
    d, items = packet
    plan = d["plans"]["std-top"]
    counts = [0] * 4
    for k, v in items.items():
        a, b = v["std"], v["top"]
        truth = d["labels"][k]["service"]
        choices = [a["pick"], b["pick"] or a["pick"]]
        for f in ("second", "other"):
            if a["pick"] != b["pick"] and b["pick"]:
                assert min(a[f], b[f]) > 0 and a[f] != b[f]
                choices.append((a if a[f] > b[f] else b)["pick"])
            else:
                choices.append(a["pick"])
        counts = [c + (truth == w) for c, w in zip(counts, choices, strict=True)]
    assert counts == [73, 64, 76, 76]
    for f in ("second", "other"):
        p = plan["policies"][f]
        assert len(p["hit"]) == 15
        assert p["gain"] == ["q068", "q082", "q090"]
        assert not p["loss"] and not p["abstain"]
        assert all(d["labels"][k]["fault"] == "loss" for k in p["gain"])


def test_changed_winners_and_score(packet):
    d, items = packet
    assert len(d["visibility"]["std"]["absent"]) == 8
    assert d["visibility"]["std"]["changed"] == ["q019"]
    assert all(v["top"]["ties"] <= 1 and v["std"]["ties"] == 1 for v in items.values())
    assert items["q082"]["raw"]["pick"] == d["labels"]["q082"]["service"]


def test_tampering_fails(monkeypatch):
    monkeypatch.setattr(r, "DIGEST", "0" * 64)
    with pytest.raises(ValueError):
        r.verified()
