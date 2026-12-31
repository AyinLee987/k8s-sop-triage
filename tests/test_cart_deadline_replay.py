"""Synthetic GetCart rows only. No Docker, server, or real capture needed."""

from copy import deepcopy

import pytest

from scripts import cart_deadline_replay as replay


def sample():
    rows = []
    for window, arm in enumerate("HAHBBHA", 1):
        for ms in [120, 800, 800, 120] * 4:
            timeout = arm != "H" and ms == 120
            server = 3.0 if arm != "B" else 100.0 if timeout else 242.0
            rows.append(
                {
                    "seq": len(rows) + 1,
                    "window": window,
                    "arm": arm,
                    "limit_ms": ms,
                    "code": "DEADLINE_EXCEEDED" if timeout else "OK",
                    "client_ms": 121.0 if timeout else 244.0 if arm != "H" else 4.0,
                    "empty": not timeout,
                    "server_ms": server,
                    "logged_ms": server + 5,
                    "http": 200,
                    "redis_us": 0,
                    "outer_ms": 235.0 if arm == "A" else 0.0,
                    "inner_ms": 320.0 if arm == "B" else 59.99,
                    "clean": True,
                }
            )
    return rows


def test_structure_directions_and_paired_timings():
    rows = sample()
    original = deepcopy(rows)
    out = replay.replay(rows)
    assert rows == original
    assert out["passed"] and out["advance"] and not out["http_separates"]
    assert [w["direction_ok"] for w in out["windows"]] == [
        None,
        True,
        None,
        True,
        True,
        None,
        True,
    ]
    h, a, b = out["conditions"].values()
    assert h["120"]["ok_empty"] == 24 and h["800"]["timeouts"] == 0
    assert a["120"]["decision"] == {"outer": 16, "inner": 0, "unknown": 0}
    assert b["120"]["decision"]["inner"] == 16
    assert b["120"]["http"] == {"200": 16} and "decision" not in b["800"]
    assert b["short_minus_long_server_ms"] == {
        "n": 16,
        "median": -142.0,
        "range": [-142.0, -142.0],
    }


def test_logged_at_cutoff_versus_one_or_two_late_in_same_window():
    rows = sample()
    rows[16].update(logged_ms=500.0, server_ms=99.999)
    rows[19].update(logged_ms=500.001, server_ms=101.0)
    out = replay.replay(rows)
    w = out["windows"][1]["120"]
    assert out["passed"] and w["decision"] == {"outer": 7, "inner": 0, "unknown": 1}
    assert w["late_log"] == 1 and w["http"] == {"200": 7}
    rows[16]["logged_ms"] = 503.0
    assert not replay.replay(rows)["gate"]["direction"]
    rows[16].update(logged_ms=500.0, server_ms=100.0)
    assert not replay.replay(rows)["passed"]


def test_http_alone_must_separate_every_timely_short_intervention():
    rows = sample()
    for row in rows:
        if row["arm"] == "B" and row["limit_ms"] == 120:
            row["http"] = 499
    out = replay.replay(rows)
    assert out["passed"] and out["http_separates"] and not out["advance"]
    rows[48]["logged_ms"] = 510.0
    out = replay.replay(rows)
    assert out["visible_http_disjoint"] and not out["http_separates"]
    rows[48].update(logged_ms=200.0, http=200)
    assert not replay.replay(rows)["visible_http_disjoint"]


@pytest.mark.parametrize(
    "i,field,value",
    [
        (16, "server_ms", None),
        (16, "logged_ms", None),
        (16, "http", None),
        (17, "redis_us", None),
        (16, "outer_ms", 234.99),
        (48, "inner_ms", 320.01),
        (48, "outer_ms", 60.0),
        (0, "inner_ms", 60.0),
        (22, "outer_ms", None),
        (75, "clean", False),
        (16, "code", "CANCELLED"),
        (16, "empty", True),
        (17, "empty", False),
        (49, "code", "UNAVAILABLE"),
        (0, "server_ms", 100.0),
        (1, "code", "DEADLINE_EXCEEDED"),
    ],
)
def test_bad_capture_or_outcome_cannot_pass(i, field, value):
    rows = sample()
    rows[i][field] = value
    out = replay.replay(rows)
    assert not out["passed"] and not out["advance"]
    assert any(i + 1 in ids for ids in out["problems"].values())


@pytest.mark.parametrize(
    "patch",
    [
        {"seq": True},
        {"window": 2},
        {"arm": "B"},
        {"limit_ms": 800},
        {"foo": 2},
        {"empty": 1},
        {"clean": "yes"},
        {"redis_us": False},
        {"client_ms": float("nan")},
        {"inner_ms": -0.01},
    ],
)
def test_invalid_row_is_rejected(patch):
    rows = sample()
    rows[0].update(patch)
    with pytest.raises(ValueError):
        replay.replay(rows)


def test_offline_verification_needs_digest_and_exact_recomputation(monkeypatch):
    rows = sample()
    with pytest.raises(ValueError):
        replay.replay(rows[:-1])
    archive = {"rows": rows, "result": replay.replay(rows)}
    monkeypatch.setattr(replay.h, "get", lambda path: archive)
    monkeypatch.setattr(replay, "DIGEST", replay.h.digest(archive))
    assert replay.verified() == archive
    archive["result"]["passed"] = False
    with pytest.raises(ValueError):
        replay.verified()
    monkeypatch.setattr(replay, "DIGEST", replay.h.digest(archive))
    with pytest.raises(ValueError):
        replay.verified()
