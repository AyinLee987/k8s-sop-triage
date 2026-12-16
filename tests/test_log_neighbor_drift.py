"""Comparisons with a memory-only page double. CLI runs also exercise pinned Holmes."""

import json
from types import SimpleNamespace

import pytest

from scripts import log_neighbor_drift as drift


@pytest.fixture
def harness(monkeypatch):
    local = SimpleNamespace(filter_logs=lambda: None, fixed=False, reads=[], prefixes=[], break_page=None)
    pinned = drift.frames.pinned
    monkeypatch.setattr(pinned, "_load", lambda _: local)
    monkeypatch.setattr(pinned, "install", lambda _: setattr(local, "fixed", True))
    monkeypatch.setattr(pinned, "check_loaded", lambda api: None)

    def query(api, previous, current, *, start, end, limit):
        assert api is local and limit == 1
        assert local.fixed or (start % 1000 == end % 1000 == 0)
        second = int(drift.frames._Clock.now(pinned.BASE.tzinfo).timestamp() - pinned.BASE.timestamp())
        points = previous + current
        assert max(points) <= second * 1000
        local.reads.append((second, previous, current, start, end))
        hits = sorted(t for t in points if start <= t <= end)
        page = f"private-text {second} {start} {end} {len(points)} {len(hits)}"
        if (points, end) == local.break_page:
            page += " "
        return {
            "page": page,
            "params": {"limit": limit},
            "applied": [start, end],
            "eligible": len(hits),
            "kept": hits[-limit:],
            "input": points,
        }

    def evidence(api, initial):
        assert initial["eligible"] == 0 and initial["applied"] == [0, 1000]
        points = initial["input"]
        local.prefixes.append(points)
        return drift.log_neighbors.summarize(
            [10_000 + t for t in points], left_ms=10_000, right_ms=11_000, expected=len(points)
        )

    monkeypatch.setattr(drift.frames, "trial", query)
    monkeypatch.setattr(drift, "_evidence", evidence)
    return local


def test_one_decision_per_prefix_and_identical_pages_can_reverse_winner(harness, tmp_path):
    original_clock = drift.frames._Clock
    result = drift.reproduce(tmp_path)
    assert drift.frames._Clock is original_clock
    assert harness.prefixes == [(-50, 1900), (-50,)] * 2
    assert [r[0] for r in harness.reads] == ([120] + [125] * 10 + [1] + [125] * 4) * 2
    for name, width in (("upstream", 1000), (drift.MODE, 100)):
        mode = result["modes"][name]
        shared = mode["shared"]
        assert shared["initial_rows"] == 2
        assert shared["policy_expansion"] == {"before_ms": width, "after_ms": 0}
        assert shared["identical_retry_pages"] == {
            "A_D_baseline": True,
            "A_D_policy": True,
            "B_C_policy": True,
        }
        cases = shared["cases"]
        assert {k: r["outcome"] for k, r in cases.items()} == {
            "A": "gained",
            "B": "lost",
            "C": "both_missed",
            "D": "lost",
            "drop_previous": "lost",
        }
        assert cases["D"]["change"] == "synthetic_replacement"
        for key, direction in (("A", "before"), ("D", "after")):
            row = cases[key]
            assert row["old_nearest_retained"] and row["policy"]["old_nearest_shown"]
            assert row["nearest"] == direction
            assert row["policy"]["nearest_shown"] == (key == "A")
            assert row["baseline"]["eligible"] == 2 and row["baseline"]["shown"] == 1
        for key in ("B", "C", "drop_previous"):
            assert not cases[key]["old_nearest_retained"]
            assert cases[key]["policy"]["eligible"] == 0
        assert cases["drop_previous"]["next_rows"] == 1
        assert cases["B"]["baseline"]["nearest_shown"] and not cases["C"]["baseline"]["nearest_shown"]


def test_append_can_change_nearest_or_make_the_original_window_nonempty(harness, tmp_path):
    for mode in drift.reproduce(tmp_path)["modes"].values():
        append = mode["append"]
        assert append["initial_rows"] == 1
        after = append["cases"]["just_after"]
        assert after["old_nearest_retained"] and after["policy"]["old_nearest_shown"]
        assert after["nearest"] == "after" and after["in_window"] == 0 and after["outcome"] == "lost"
        edge = append["cases"]["right_endpoint"]
        assert edge["in_window"] == 1 and edge["nearest"] == "inside" and edge["outcome"] == "retained"
        assert edge["old_nearest_retained"] and not edge["policy"]["old_nearest_shown"]
        for arm in ("baseline", "policy"):
            assert edge[arm]["in_window_shown"] and edge[arm]["eligible"] == 2
        assert mode["totals"] == {
            "cases": 7,
            "retained": 1,
            "gained": 1,
            "lost": 4,
            "both_missed": 1,
            "baseline_hits": 5,
            "policy_hits": 2,
            "old_nearest_retained": 4,
            "window_nonempty": 1,
        }


@pytest.mark.parametrize("difference", [((-50, 1020), 2000), ((-50, 1020), 1000), ((121000, 124000), 1000)])
def test_even_a_trailing_space_breaks_each_claim(harness, difference, tmp_path, capsys):
    harness.break_page = difference
    out = tmp_path / "unused.json"
    original_clock = drift.frames._Clock
    with pytest.raises(SystemExit) as exc:
        drift.main(["--source", str(tmp_path), "--out", str(out)])
    assert exc.value.code == 2 and not out.exists()
    assert "private-text" not in capsys.readouterr().err and drift.frames._Clock is original_clock


def test_anonymous_new_report_only(harness, tmp_path, capsys):
    out = tmp_path / "summary.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    assert drift.main(args) == 0
    content = out.read_text(encoding="utf8")
    assert json.loads(content)["synthetic"]
    captured = capsys.readouterr()
    for token in ("private-text", "121000", "124000", "1900", "1020"):
        assert token not in content + captured.out + captured.err
    with pytest.raises(SystemExit) as exc:
        drift.main(args)
    assert exc.value.code == 2 and out.read_text(encoding="utf8") == content
