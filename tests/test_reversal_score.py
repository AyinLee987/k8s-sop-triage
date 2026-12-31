from scripts.reversal_score import classify, score


def row(case, a="x", b="y", initial="hold", last="send", arm="TL"):
    return {
        "version": 337,
        "arm": arm,
        "case": case,
        "first": {"service": a, "dispatch": initial},
        "last": {"service": b, "dispatch": last},
    }


def test_symmetric_trajectory_is_not_a_positive_match():
    rows = {"a": row("u1"), "b": row("u2", "y", "x"), "c": row("q1")}
    d = score(rows, {"u1": "y", "u2": "y", "q1": "x"})["levels"]
    assert d["strict"]["size"] == d["ignore_dispatch"]["size"] == 0
    assert d["undirected"]["size"] == 1 and d["undirected"]["edges"][0]["reversed"]


def test_intent_and_schema_are_separate():
    rows = {
        "a": row("u1"),
        "b": row("u2", initial="send"),
        "c": row("u3", arm="ML"),
        "d": row("u4", last="hold"),
        "e": row("u5", last="hold"),
    }
    d = score(rows, {"u1": "y", "u2": "x", "u3": "x", "u4": "x", "u5": "y"})["levels"]
    assert d["strict"]["size"] == d["both_sent"]["size"] == 0
    assert d["last_hold"]["size"] == 1
    assert len(d["ignore_first_dispatch"]["edges"]) == 1
    assert len(d["ignore_arm"]["edges"]) == 2
    assert d["ignore_dispatch"]["size"] == 2


def test_a_ticket_repeated_across_views_is_counted_once():
    inputs = {
        arm + case: row(case, arm=arm) for arm in ["ML", "TL"] for case in ["u1", "u2"]
    }
    d = score(inputs, {"u1": "x", "u2": "y"})["levels"]
    assert len(d["strict"]["edges"]) == 2
    assert d["new_send"]["size"] == d["strict"]["size"] == 1
    assert not d["strict"]["passed"]


def test_unknown_service_or_missing_receipt_is_not_a_bad_switch():
    assert classify({**row("u1"), "first": None}, "x") == "missing"
    assert classify(row("u1", b=None), "x") == "invalid"
    assert classify(row("u1", b="x"), "y") == "same_wrong"
    assert classify(row("u1", b="x"), "x") == "same_hit"
    assert classify(row("u1"), "z") == "other_wrong"


def test_only_eligible_primary_levels_can_pass():
    rows = {}
    targets = {}
    for i in range(5):
        dest = "d" + str(i)
        for prefix, target in [("uA", "x"), ("uB", dest)]:
            case = prefix + str(i)
            rows[case] = row(case, b=dest, initial="send")
            targets[case] = target
    levels = score(rows, targets)["levels"]
    assert levels["strict"]["passed"] and levels["both_sent"]["passed"]
    assert levels["ignore_first_dispatch"]["passed"] is None
