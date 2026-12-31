from scripts import first_alert as t


def row(stamp, ident):
    return stamp, ident, "caller", "server"


def test_time_and_dedup():
    rows = [
        row(60, "c"),
        row(0, "a"),
        row(4, "a"),
        row(4, "b"),
        row(60, "c"),
        row(60, "d"),
        row(61, "e"),
    ]
    stamp, batch = t.burst(rows)
    assert stamp == 61 and len(batch) == 5 and min(r[0] for r in batch) == 4
    assert t.ballot(batch, 2)["votes"] == {"caller": 4}
    assert t.burst([row(0, "a"), row(1, "b"), row(60, "c")]) == (None, [])


def test_multiple_votes_and_unknown():
    vote = t.ballot(
        [row(1, "x"), row(2, "x"), (2, "x", "a", None), (2, "x", None, None)], 2
    )
    assert vote == {
        "votes": {"caller": 1, "a": 1},
        "unknown": 1,
        "pick": None,
        "tie": True,
    }


def test_stamp_edges():
    rows = [(0, "a", 0), (90, "b", 0), (150, "a", 1), (299, "b", 0), (300, "b", 1)]
    assert (
        t.at_cut([r for r in rows if r[0] != 90], ["a", "b"], 301)["reason"]
        == "no_baseline"
    )
    assert t.at_cut(rows, ["a", "b"], 300)["pick"] == "a"
    assert t.at_cut(rows, ["a", "b"], 301)["pick"] == "b"
    assert t.at_cut(rows[1:], ["a", "b"], 300)["reason"] == "short"
    assert t.at_cut(rows, ["a", "b"], 302)["reason"] == "short"
    assert t.at_cut(rows, ["a", "b"], None)["reason"] == "no_alert"


def test_multiple_services_and_repeat():
    rows = [(0, "a", 1), (150, "a", 1), (299, "b", 1)]
    assert t.at_cut(rows, ["a", "b"], 300)["reason"] == "multiple"
    assert t.at_cut(rows, ["a"], 300)["reason"] == "repeated"
    assert t.at_cut(rows, ["b"], 300)["reason"] == "no_baseline"
