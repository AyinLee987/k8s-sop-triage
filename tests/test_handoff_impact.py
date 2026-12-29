"""Clock, audience and endpoint checks for the ad and order handoff."""

import pytest

from scripts import handoff_impact as m

POD = "frontend-sample"


def triplet(key="q", session="user", ms=109):
    def event(message, at, **extras):
        return {
            "http.req.path": "/",
            "http.req.method": "GET",
            "session": session,
            "http.req.id": key,
            "message": message,
            "timestamp": f"2026-01-01T00:00:00.{at:03d}Z",
            **extras,
        }

    return [
        event(m.strict.START, 0),
        event(
            m.front._AD,
            106,
            error="failed to get ads: rpc error: code = DeadlineExceeded desc = slow",
        ),
        event(m.front._DONE, 109, **{"http.resp.status": 200, "http.resp.took_ms": ms}),
    ]


def pairs(objects):
    return m.pair([m.h.encode(v) for v in objects], POD)


def test_actor_and_completion_order_are_independent():
    bot = next(s for s in m.front.remediate.AMBIENT_SESSIONS if s.endswith("a002"))
    raw = triplet("b", bot) + triplet("u")
    records, meta = pairs(raw)
    assert not meta["missed"]
    left = m.summarize(records, 0, 2)
    right = m.summarize(records, 0, 3)
    assert left["tail"]["user"] == right["tail"]["user"]
    assert left["tail"]["crawler"] == right["sample"]["crawler"]


def test_strict_clock_keeps_earlier_pair():
    events = triplet(ms=111)
    found, meta = pairs(events)
    row = m.summarize(found, 0, 3)["sample"]["user"]["ad_timeout"]
    assert row["n"] == row["missing_duration"] == 1 and row["strict"] == 0
    assert meta["missed"] == []


@pytest.mark.parametrize("change", ["pod", "duplicate", "order", "session", "key"])
def test_competing_and_unattributable_warnings(change):
    events = triplet()
    if change == "pod":
        events[0]["pod"] = "another"
    if change == "duplicate":
        events.append(events[1])
    if change == "order":
        events.reverse()
    if change == "session":
        events[2]["session"] = "someone"
    if change == "key":
        events[1]["http.req.id"] = None
    matches, meta = pairs(events)
    assert matches == [] and meta["missed"]


def test_archived_impact():
    data = m.check()
    assert [
        x["first_cut"]["sample"]["user"]["ad_refused"]["slow"] for x in data.values()
    ] == [0, 0, 1]
    fv = data["233"]
    current = fv["first_cut"]["sample"]["user"]
    assert current["ad_refused"]["n"] == current["ad_refused"]["ok_200"] == 268
    assert (
        current["ad_refused"]["home"] == 48 and current["ad_refused"]["product"] == 220
    )
    assert current["refusal"]["elapsed_ms"] == 9 and current["refusal"]["slow"] == 0
    old = fv["first_cut"]["before"]
    assert (
        old["crawler"]["ad_timeout"]["strict"] == 4
        and old["user"]["ad_timeout"]["strict"] == 24
    )
    assert fv["last_cut"]["sample"]["user"] == current
    assert fv["last_cut"]["sample"]["crawler"] != fv["first_cut"]["sample"]["crawler"]
