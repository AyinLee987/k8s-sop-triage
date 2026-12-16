"""Compare synthetic, independently timestamped completions with aggregate-only reconstruction."""

import json
from copy import deepcopy

import pytest

from experiments.business import cart_exposure as lab
from triage.log_time import timestamp_ns

MS = 1_000_000
PRIVATE = "synthetic-private"
ANCHOR = timestamp_ns("2026-04-03T08:00:00.120+08:00")


def trial(arm, post, get=100):
    acquired = 80_000 if arm == "shared" else 6_000

    def counts(failed, added):
        slow = int(added and post >= 180)
        values = ([get + 8] if failed else []) + ([post] if added else [])
        return {
            "requests": len(values),
            "http_500": int(failed),
            "p50_ms": max(values, default=None),
            "slow_180ms": slow,
            "slow_non_error": slow,
        }

    return {
        "arm": arm,
        "http": {
            "get_ms": get + 8,
            "post_ms": post,
            "get_lead_ns": 8 * MS,
            "get_error_ns": (get - 1) * MS,
            "get_end_ns": get * MS,
            "post_end_ns": post * MS,
            "all": counts(True, True),
            "window": counts(get >= 120, post >= 120),
        },
        "cache_us": {
            "fail_enter": 1000,
            "add_wait": 6000,
            "fail_release": 80_000,
            "add_acquired": acquired,
            "set_enter": acquired + 500,
            "set_done": acquired + 100_500,
        },
    }


@pytest.fixture
def capture():
    return {
        "version": 1,
        "cutoff_ms": 120,
        "revision": lab.cart_window.upstream.REVISION,
        "warmup": [trial("isolated", 145), trial("shared", 225)],
        "pairs": [
            [trial("shared", 295), trial("isolated", 120)],
            [trial("isolated", 119), trial("shared", 230, get=120)],
        ],
    }


def records(post, get=100):
    return [
        {
            "message": "request complete",
            "timestamp": f"2026-04-03T08:00:00.{end:03d}+08:00",
            "http.req.method": method,
            "http.req.id": PRIVATE + method,
            "session": PRIVATE + "-" + method,
            "http.req.path": "/cart",
            "http.resp.status": code,
            "http.resp.took_ms": duration,
        }
        for method, code, end, duration in (("GET", 500, get, get + 8), ("POST", 302, post, post))
        if end >= 120
    ]


def test_shift_epoch_without_exposing_starts_or_identifiers(monkeypatch):
    http = trial("shared", 295)["http"]
    actual = lab._read(ANCHOR, records(295))
    assert actual[0] == http["window"]
    read = lab._read
    seen = []

    def inspect(start, rows):
        seen.append(start)
        assert start != ANCHOR
        assert PRIVATE not in json.dumps(rows)
        (row,) = rows
        assert row["message"] == "request complete"
        assert timestamp_ns(row["timestamp"]) - start == 175 * MS
        return read(start, rows)

    monkeypatch.setattr(lab, "_read", inspect)
    assert lab._restore(http) == actual and len(seen) == 1
    assert read(ANCHOR + MS, records(295))[1]["nominal"]["sum_before_min_ms"] == 121
    assert read(ANCHOR, [])[1] is None


@pytest.mark.parametrize("defect", ["status", "extra_read", "mismatch", "missing"])
def test_damaged_or_nonidentical_observations_cannot_be_evidence(monkeypatch, defect):
    observe = lab.window_exposure.observe

    def faulty(client, start, **kwargs):
        stats, view = observe(client, start, **kwargs)
        if defect == "extra_read":
            client._run([], 1)
        elif defect == "mismatch":
            stats["requests"] = True
        elif defect == "missing":
            view = None
        return stats, view

    monkeypatch.setattr(lab.window_exposure, "observe", faulty)
    rows = records(295)
    if defect == "status":
        rows[0]["http.resp.status"] = False
    with pytest.raises(ValueError):
        lab._read(ANCHOR, rows)


def test_only_post_alone_contributes_but_other_scheduled_arms_are_retained(capture):
    saved = deepcopy(capture)
    result = lab.evaluate(capture)
    assert capture == saved
    assert result["summary"] == {
        "scheduled": 4,
        "post_only": 2,
        "slow_posts": 1,
        "nominal": {"crossing": 2, "slow_needs_before": 1},
        "sensitivity": {"crossing": 1, "slow_needs_before": 0},
    }
    slow, edge, empty, both = result["windows"]
    assert slow["observed_after_cutoff_ns"] == 175 * MS
    assert slow["nominal"] == {"crossing": 1, "slow_needs_before": 1, "sum_before_min_ms": 120}
    assert slow["sensitivity"] == {"crossing": 1, "slow_needs_before": 0, "sum_before_min_ms": 115}
    assert edge["observed_after_cutoff_ns"] == 0 and edge["sensitivity"]["crossing"] == 0
    assert empty == {"arm": "isolated", "post_only": False}
    assert both == {"arm": "shared", "post_only": False}


def test_no_eligible_window_does_not_turn_warmups_into_evidence(capture):
    capture["pairs"][0] = [trial("shared", 295, get=120), trial("isolated", 119)]
    result = lab.evaluate(capture)
    assert result["summary"]["scheduled"] == len(result["windows"]) == 4
    assert result["summary"]["post_only"] == result["summary"]["slow_posts"] == 0
    assert all(row["post_only"] is False for row in result["windows"])


@pytest.fixture
def simulated(monkeypatch, capture):
    calls = []

    def collect(source, pairs, *, on_window):
        calls.append((source, pairs))
        for post, get in ((145, 100), (225, 100), (295, 100), (120, 100), (119, 100), (230, 120)):
            on_window(ANCHOR, records(post, get))
        return capture

    monkeypatch.setattr(lab.cart_window, "capture", collect)
    return calls


def test_run_checks_even_warmups_and_excluded_windows(capture, simulated, tmp_path):
    result = lab.run(tmp_path, 2)
    assert simulated == [(tmp_path, 2)]
    assert result == {"version": 1, "mode": "loopback", "capture": capture, "check": lab.evaluate(capture)}
    assert PRIVATE not in json.dumps(result)
    capture["warmup"][0] = trial("isolated", 146)
    with pytest.raises(ValueError):
        lab.run(tmp_path, 2)
    capture["warmup"][0] = trial("isolated", 145)
    # A 1 ms shift is indistinguishable in both profiles. At 5 ms only
    # the sensitivity profile changes, even though the main metrics agree.
    assert lab._read(ANCHOR, records(230, 120)) == lab._read(ANCHOR, records(230, 121))
    changed = trial("shared", 230, get=125)
    assert changed["http"]["window"] == capture["pairs"][1][1]["http"]["window"]
    capture["pairs"][1][1] = changed
    with pytest.raises(ValueError):
        lab.run(tmp_path, 2)
    with pytest.raises(ValueError):
        lab.evaluate(capture, actual=[])


@pytest.mark.parametrize("legacy", [False, True])
def test_cli_distinguishes_reconstruction_and_rejects_changed_archive(tmp_path, simulated, capsys, legacy):
    source, original, replay = (tmp_path / name for name in ("source", "one.json", "two.json"))
    assert lab.main(["--source", str(source), "--pairs", "2", "--out", str(original)]) == 0
    report = json.loads(original.read_bytes())
    assert (
        report["mode"] == "loopback" and json.loads(capsys.readouterr().out) == report["check"]["summary"]
    )
    archive = lab.cart_window.report(report["capture"]) if legacy else deepcopy(report)
    original.write_text(json.dumps(archive), encoding="utf8")
    saved = original.read_bytes()
    args = ["--replay", str(original), "--out", str(replay)]
    assert lab.main(args) == 0 and original.read_bytes() == saved
    assert json.loads(replay.read_bytes()) == {
        "version": 1,
        "mode": "reconstructed",
        "check": report["check"],
    }
    assert json.loads(capsys.readouterr().out) == report["check"]["summary"]
    with pytest.raises(SystemExit):
        lab.main(args)
    summary = archive["analysis"] if legacy else archive["check"]["summary"]
    summary["scheduled"] = PRIVATE
    original.write_text(json.dumps(archive), encoding="utf8")
    failed = tmp_path / "failed.json"
    with pytest.raises(SystemExit) as exc:
        lab.main([*args[:-1], str(failed)])
    output = capsys.readouterr()
    assert exc.value.code == 2 and not failed.exists() and not output.out and PRIVATE not in output.err
    assert simulated == [(source, 2)]
