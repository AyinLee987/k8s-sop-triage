from scripts import quota_matched_result as r


def test_matching_only_an_already_credited_target_cannot_promote():
    data = {
        "k": r.t.choices(
            {
                "a": {"drop": True, "span": 30, "ratio": "1/2"},
                "b": {"drop": False, "span": 30, "ratio": "3/4"},
            },
            3,
        )
    }
    assert not r.summarize(data, {"k": ["a", "credited"]})["gate"]
    assert r.summarize(data, {"k": ["a", "missed"]})["gate"]
    assert r.summarize(data, {"k": ["b", "missed"]})["lost"] == ["k"]


def test_sources_do_not_share_a_denominator():
    d = r.verified()
    assert d["history"]["extra"] == ["FL08-r1"]
    assert d["snapshot"]["extra"] == []
    assert not d["advance"]
