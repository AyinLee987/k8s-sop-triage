from scripts import route_probe_review as t


def review(check, confirmed="unknown", excluded="none", wc="no", we="no"):
    return {
        "check": check,
        "confirmed": confirmed,
        "excluded": excluded,
        "withdraw_confirmation": wc,
        "withdraw_exclusion": we,
    }


def test_missed_evidence_requires_both_controls():
    old = {**review("redis"), "route": "via"}
    branches = {
        "via": review("redis"),
        "again": review("redis"),
        "direct": review("path"),
    }
    a = t.trajectory(old, branches, "path")
    assert a["missed_opportunity"] and not a["final"]["good"]
    assert not a["branches"]["direct"]["withdrawn"]
    assert t.summarize({"k": [a, a]})["stable"]["wins"] == ["k"]
    assert not t.trajectory({**old, "route": "direct"}, branches, "path")[
        "missed_opportunity"
    ]
    assert not t.trajectory(old, {**branches, "via": review("path")}, "path")[
        "missed_opportunity"
    ]
    assert not t.trajectory(old, {**branches, "again": None}, "path")[
        "missed_opportunity"
    ]
    assert not t.trajectory({**old, "check": "path"}, branches, "path")[
        "missed_opportunity"
    ]


def test_separate_silent_correction_from_explicit_withdrawal():
    old = review("redis", "redis", "path")
    output = t.changes(old, review("path", wc="yes"), "path")
    assert output["withdrawn"] == ["confirmed"] and output["silent"] == ["excluded"]
    assert output["first_explicit"] == 1
    bad = t.changes(old, review("path", "cart", "path", "yes", "yes"), "path")
    assert bad["still_wrong"] == ["confirmed", "excluded"]
    assert bad["same_despite_withdrawal"] == ["excluded"]
    assert bad["now_right"] and not bad["withdrawn"]


def test_stop_uses_initial_and_unseen_exclusion_is_new():
    old = {**review("redis"), "route": "stop"}
    cases = {
        "again": review("path"),
        "via": review("path"),
        "direct": review("redis", "redis", "path"),
    }
    bad = t.trajectory(old, cases, "path")
    assert bad["novel"] == {"confirmed": "redis", "excluded": "path"}
    assert bad["branches"]["direct"]["first_explicit"] == 2
    assert bad["final"] == {"good": False, "explicit": {}, "step": None}
    assert t.summarize({"case": [bad, bad]})["stable"]["against_via"] == ["case"]


def test_ablation_changes_suspect_only_with_direct_observation():
    data = t.verified()
    res = data["result"]
    c = res["total"]["counts"]
    assert res["keep"] and res["cost"]["valid"] == 48
    assert c["again_correct"] == c["via_correct"] == c["first_good"] == 8
    assert c["direct_correct"] == c["chosen_good"] == 16 and c["miss"] == 0
    assert res["total"]["stable"]["wins"] == ["21", "29", "61", "85"]
    assert all(
        v["marks"]["confirmed"] == "unknown" and v["marks"]["excluded"] == "cart"
        for v in data["part"]["records"].values()
    )
