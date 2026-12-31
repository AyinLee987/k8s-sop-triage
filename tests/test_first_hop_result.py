from scripts import first_hop_result as r


def test_original_denominators_and_window_flows():
    sealed = r.verified()
    for section, n, votes in (("q", 20, 189), ("u", 30, 104)):
        cov = sealed["coverage"][section]
        assert cov["n"] == n and cov["votes"] == votes
        by_window = cov["windows"]
        for counts in by_window.values():
            assert sum(counts["states"].values()) == votes
            rebuilt = by_window["now"]["states"].copy()
            for transition, count in counts["changes"].items():
                before, after = transition.split(">")
                rebuilt[before] -= count
                rebuilt[after] += count
            assert rebuilt == counts["states"]


def test_frozen_first_hop_eligibility():
    for event in r.t.verified().values():
        ok = all(
            c["sender"] and c["n"] >= 10 and c["states"]["paired"] / c["n"] >= 0.8
            for c in event["controls"]
        )
        assert event["absent"] == (event["windows"]["now"]["missing"] == event["total"])
        assert event["strict"] == (ok and event["absent"])
