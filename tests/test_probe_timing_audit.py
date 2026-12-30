"""Validate the operator's evidence independently of any specific report text."""

import pytest

from scripts import probe_timing_audit as a


@pytest.mark.parametrize(
    ("n", "slow", "out"),
    [(9, 9, None), (10, 8, "path"), (11, 8, None), (10, 2, "service"), (12, 3, None)],
)
def test_one_candidate_and_valid_coverage_required(n, slow, out):
    z = {"cartservice": {"slow": slow, "success": n}}
    assert a.route(["cartservice"], z) == (["cartservice", out] if out else None)
    assert a.route(["cartservice", "adservice"], z) is None
    assert a.route(["cartservice"], None) is None


def events(shift=0):
    return [
        [method, i - 2, 590, (i + shift) * 1000000000, 590000000, True, True]
        for i in [3, 40, 75, 100, 120, 144, 180]
        for method in ("health", "business")
    ]


def test_gap_before_a_later_observed_call_prevents_an_unqualified_result():
    rows = events()
    for i, r in enumerate(rows):
        r[1] = 1 + i // 2
    r = a.coverage(rows, 10, 157, "app")
    assert r["business"] == {"post_window": True, "last_start_to_cut_ms": 13000}
    assert not a.coverage(rows[:-1], 10, 157, "app")["business"]["post_window"]
    with pytest.raises(ValueError):
        a.coverage(rows[:4] + rows[5:], 10, 157, "app")


def example():
    raw = {"start": {"end": 10}, "observed": 157}
    rows = events()
    for i, r in enumerate(rows):
        r[1] = 1 + i // 2
    batch = {
        "start": 15,
        "end": 148,
        "rows": [
            [turn, s, True, 1000000, 12 * turn + 0.1 * i]
            for turn in range(12)
            for i, s in enumerate(sorted(a.fx.PORTS))
        ],
    }
    timing = {
        "events": rows,
        "begin": 10,
        "end": 157,
        "initial": "a" * 64,
        "final": "a" * 64,
        "modes": a.meter.activity(rows, 10, 157, "app"),
        "connections": {
            "batch": batch,
            "endpoints": a.meter.summarize(batch),
            "before": 13,
            "after": 150,
        },
    }
    return timing, raw


def test_connection_coverage_is_checked_by_both_clocks():
    t, r = example()
    o = a.instrumentation(t, r, "H02")
    assert o["tcp"] and o["aligned"] and o["window"] == [5, -9]
    t["connections"]["after"] = 159
    assert a.instrumentation(t, r, "H02")["tcp"] is None
    t["connections"] = {"missing": "Timeout"}
    assert a.instrumentation(t, r, "H02")["tcp"] is None
    t["final"] = "b" * 64
    with pytest.raises(ValueError):
        a.instrumentation(t, r, "H02")


def test_scope_and_aggregates_cannot_be_substituted():
    t, r = example()
    with pytest.raises(ValueError):
        a.instrumentation(t, r, "H01")
    t["connections"]["endpoints"]["adservice"]["slow"] = 1
    with pytest.raises(ValueError):
        a.instrumentation(t, r, "H02")


def test_visibility_check_distinguishes_fixture_command_from_setting(tmp_path):
    row = {"seats": {"A": "slot"}}
    d = tmp_path / "seats" / "slot" / "observed"
    d.mkdir(parents=True)
    for i, text in enumerate(["/opt/measurement/entry.py", "netem applied: 1"], 1):
        a.h.put(
            d / f"{i:02d}.json",
            {"data": text, "sha": a.hashlib.sha256(text.encode()).hexdigest()},
        )
        assert a.check_queries(tmp_path, row) == {
            "pages": i,
            "entry_visible": True,
            "leak": i == 2,
        }


@pytest.mark.parametrize(
    "change", ["ok", "ready", "collect", "bad-reset", "unrelated", "late", "tamper"]
)
def test_interrupted_attempt_must_precede_delivery(tmp_path, change):
    marks = [
        "confirmed, waiting 600s",
        "restoring",
        "verify_recovered ok",
        "home_latency ok",
        "verify_healthy ok",
        "home_latency ok",
        "failed",
    ]
    if change in ("ready", "collect"):
        marks.insert(1, change)
    if change == "bad-reset":
        marks[-3] = "failure"
    err = "different" if change == "unrelated" else "source workload changed"
    delay = "10:02" if change == "late" else "07:32"
    rows = [
        f"2026-12-30T17:{delay if i else '00:00'}Z {s}" for i, s in enumerate(marks)
    ]
    (tmp_path / "status").write_text("\n".join(rows))
    (tmp_path / "finish").touch()
    (tmp_path / "baseline.json").write_text("{}")
    (tmp_path / "fault.txt").write_text(f"ValueError: {err}")
    files = {
        p.name: a.hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()
    }
    if change == "tamper":
        (tmp_path / "baseline.json").write_text("[]")
    if change == "ok":
        begin, end = a.interruption_window(tmp_path, files)
        assert end - begin == 452
        with pytest.raises(ValueError):
            a.interruption_window(tmp_path, files, control=True)
        (tmp_path / "control.json").write_bytes(b"{}")
        files["control.json"] = a.hashlib.sha256(b"{}").hexdigest()
        with pytest.raises(ValueError):
            a.interruption_window(tmp_path, files)
        assert a.interruption_window(tmp_path, files, control=True) == [begin, end]
    else:
        with pytest.raises(ValueError):
            a.interruption_window(tmp_path, files)
