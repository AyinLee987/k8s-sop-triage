"""Public checks on the frozen staged investigation. No private data needed."""

import pytest

from scripts import rollout_log_replay as replay


def test_fractional_utc_and_non_log_trailer():
    base = "2026-12-29T00:00:01"
    times = [base + ".1Z", base + "Z", base + ".01Z"]
    text = "\n".join(t + " value" for t in times) + "\n# oncall-page after=10"
    assert replay.times(text) == [times[1], times[0], 3]
    assert replay.times("no entries") is None


def test_preserve_argument_digest_but_omit_filter_instance_and_command():
    x = {
        "args": {"command": "logs frontend-abcd-efg", "include": "personal"},
        "n": 1,
        "batch": 2,
        "ok": True,
        "lines": 4,
        "span": None,
        "pod": "current",
    }
    a = replay.expose(x)
    assert a["service"] == "frontend" and a["filtered"] and not a["paged"]
    assert "personal" not in str(a) and "abcd" not in str(a) and "args" not in a
    assert (
        a["event"]
        != replay.expose({**x, "args": {"command": "logs frontend-abcd-efg"}})["event"]
    )
    with pytest.raises(ValueError):
        replay.expose({**x, "args": {"command": "logs private-abcd-efg"}})


def test_repeats_ignore_overlap_and_different_arguments():
    def action(n, b, key, ok=False):
        return {"n": n, "batch": b, "event": key, "ok": ok}

    actions = [
        action(1, 1, "x"),
        action(2, 1, "x"),
        action(3, 2, "y"),
        action(4, 2, "x"),
        action(5, 3, "y", True),
    ]
    assert replay.repeats(actions) == [4]


def test_public_staged_totals_are_paired():
    rows = replay.h.get(replay.FILE)
    assert replay.summarize(rows)["counts"] == {
        "sessions": 4,
        "queries": 32,
        "first": 26,
        "errors": 0,
        "ms": 573470,
        "repeats": 0,
        "logs": 21,
        "current": 21,
        "substitutions": 0,
        "gap_noted": 8,
    }
    assert all(not row["review"]["primary"] for row in rows.values())
    assert [
        (s, v["review"]["quoted_at"])
        for s, v in rows.items()
        if v["review"]["secondary"]
    ] == [("01", "report"), ("02", "findings")]
    rows["02"]["actions"][0]["ok"] = False
    with pytest.raises(ValueError):
        replay.summarize(rows)
