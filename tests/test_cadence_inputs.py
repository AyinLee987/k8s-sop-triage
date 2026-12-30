"""R317. The replay may only use data actually returned before submission."""

import json

import pytest

from scripts import cadence_inputs as c

FIRST = c.timestamp_ns("2026-11-01T12:30:00Z")
LAST = FIRST + 6 * 10**9


def line(k, t, start=True, path="/cart", ms=1001, session="ordinary"):
    stamp = f"2026-11-01T12:30:0{t}Z"
    data = {
        "http.req.id": k,
        "http.req.method": "GET",
        "http.req.path": path,
        "session": session,
        "timestamp": stamp,
        "message": c.START if start else c.END,
    }
    if not start:
        data.update({"http.resp.status": 200, "http.resp.took_ms": ms})
    return stamp + " " + json.dumps(data)


def test_pairing_is_within_the_same_request_and_window():
    ambient = min(c.remediate.AMBIENT_SESSIONS)
    body = "\n".join(
        [
            line("a", 0),
            line("b", 1, session=ambient),
            line("b", 2, False, ms=1000, session=ambient),
            line("a", 3, False),
            line("x", 0),
            line("x", 6, False),
            line("x", 6, False),
            line("y", 0),
            line("y", 2, False, path="/product/ABCDEFGHIJ"),
            line("u", 1),
            line("h", 6),
            line("h", 7, False),
            line("z", 5),
            line("z", 3, False),
            line("not_in_scope", 2, path="/"),
            line("not_in_scope", 3, False, path="/"),
        ]
    )
    rows, counters = c.pairs(body, FIRST, LAST)
    assert counters == {
        "unpaired": 1,
        "boundary": 1,
        "ambiguous": 1,
        "inconsistent": 1,
        "reversed_clock": 1,
    }
    assert c.compress(rows) == {
        "n": 3,
        "ambient": [2],
        "slow": [1, 3],
        "completion_slow": [2, 3],
        "tied_starts": 0,
        "routes": {"cart": 3},
    }


def test_malformed_conflict_cannot_become_a_clean_pair():
    for broken in ("request complete", "http.req.id", "request started"):
        with pytest.raises(ValueError):
            c.pairs(
                line("a", 0)
                + "\n"
                + line("a", 1, False)
                + "\n2026-11-01T12:30:01Z {"
                + broken,
                FIRST,
                LAST,
            )
    assert c.pairs("2026-11-01T12:30:01Z empty", FIRST, LAST)[1] == {"opaque_other": 1}


def test_failure_only_counts_same_pod_if_identical():
    seen = {"n": 1, "op": "logs cartservice-aaaaa-bbbbb", "digest": "ok"}
    error = {
        "n": 2,
        "op": "logs cartservice-ccccc-ddddd",
        "code": 1,
        "absent": True,
        "detail": "(NotFound) pods unknown",
    }
    after = {**seen, "op": error["op"], "n": 3}
    assert c.errors([seen, error, after]) == [
        {
            "step": 2,
            "kind": "pod_not_found",
            "service": "cartservice",
            "before": [1],
            "after": [3],
            "same_pod": [3],
        }
    ]
    with pytest.raises(ValueError):
        c.errors([{**error, "absent": False}])


def test_only_first_complete_page_spanning_the_ticket_start_is_eligible(tmp_path):
    (tmp_path / "observed").mkdir()
    for n, offset, fields in [(1, 0, {"take": 5}), (2, 2, {}), (3, 0, {}), (4, 0, {})]:
        data = line(str(n), offset) + "\n" + line(str(n), 3, False)
        digest = c.live.checksum(data)
        op = "logs frontend-abcde-defgh"
        call = {
            "n": n,
            "op": op,
            "at": n,
            "digest": digest,
            "bytes": len(data.encode()),
        }
        reply = {"sha": digest, "args": {"command": op, **fields}, "data": data}
        c.h.put(tmp_path / f"{n:02d}.json", call)
        c.h.put(tmp_path / "observed" / f"{n:02d}.json", reply)
    assert c.page(tmp_path, FIRST, LAST)["front"]["step"] == 3
    assert c.page(tmp_path, FIRST - 1, LAST)["front"] is None
    q = tmp_path / "observed" / "03.json"
    bad = c.h.get(q)
    q.write_text(json.dumps({**bad, "data": "substituted"}))
    with pytest.raises(ValueError):
        c.page(tmp_path, FIRST, LAST)
