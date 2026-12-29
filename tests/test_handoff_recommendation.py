"""Separately verify request scope, time compatibility, warning type and actor."""

import pytest

from scripts import handoff_recommendation as m

POD = "frontend-test"


def rows(session="human", key="key"):
    def event(message, ms, **kw):
        return {
            "session": session,
            "message": message,
            "http.req.method": "GET",
            "http.req.path": "/cart",
            "http.req.id": key,
            "timestamp": f"2026-12-13T22:00:00.{ms:03d}Z",
            **kw,
        }

    return [
        event(m.START, 0),
        event(
            m.front._REC,
            198,
            severity="warning",
            error="rpc error: code = Unknown desc = x",
        ),
        event(
            m.front._DONE, 200, **{"http.resp.took_ms": 200, "http.resp.status": 200}
        ),
    ]


def classify(entries):
    return m.count([m.h.encode(v) for v in entries], 0, len(entries), POD)


def test_completion_scopes_a_request_and_background_is_not_user():
    user = rows()
    background = rows(next(iter(m.front.remediate.AMBIENT_SESSIONS)), "bot")
    out = m.count([m.h.encode(v) for v in user + background], 1, 3, POD)
    assert out["warnings"] == {"rpc": 2}
    assert out["strict"]["sample"]["user"]["rpc"]["requests"] == 1
    assert out["strict"]["tail"]["background"]["rpc"]["page_ms"] == 200


@pytest.mark.parametrize(
    ("pos", "field", "value"),
    [
        (0, "http.req.id", "other"),
        (0, "http.req.method", "POST"),
        (1, "session", "fake"),
        (1, "http.req.path", "/other"),
        (1, "severity", "info"),
        (2, "pod", "other"),
        (1, "namespace", "other"),
        (2, "timestamp", "2026-12-13T21:59:00Z"),
        (2, "http.resp.took_ms", 201),
    ],
)
def test_nonmatching_records_stay_out(pos, field, value):
    entries = rows()
    entries[pos][field] = value
    out = classify(entries)
    assert not out["strict"] and sum(out["excluded"].values()) == 1


def test_distinct_warning_mechanisms_and_duplicate_veto():
    entries = rows()
    entries[1]["error"] = (
        "failed to get recommended product info (#X): " + entries[1]["error"]
    )
    assert classify(entries)["warnings"] == {"detail": 1}
    assert classify(entries + entries)["excluded"] == {"cardinality": 2}
    entries[1]["error"] = "some new failure"
    assert classify(entries)["warnings"] == {"unclassified": 1}
    raw = [m.h.encode(v) for v in entries]
    raw.append(
        '{"message":"request complete","http.req.id":"key","http.req.id":"alias"}'
    )
    assert m.count(raw, 0, 3, POD)["excluded"] == {"ambiguous": 1}


def test_signed_results_keep_clock_conflicts():
    data = m.check()
    assert data["201"]["excluded"] == {"duration": 2}
    assert data["201"]["legacy_before"]["catalog_detail_warning"] == 2
    assert data["250"]["strict"].keys() == {"before"}
    older = data["250"]["strict"]["before"]
    assert older["user"]["rpc"]["requests"] == 9
    assert older["user"]["rpc"]["http_200"] == 9
    assert (
        older["background"]["rpc"]["page_ms"] + older["user"]["rpc"]["page_ms"]
        == 152700
    )
