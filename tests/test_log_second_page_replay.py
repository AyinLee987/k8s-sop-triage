"""Synthetic controls for measuring retained log pages without exposing their contents."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import page
from test_log_handoff_pages import record

from scripts import log_second_page_replay as study


def _rows(lines, n=5, byte_cap=None):
    return {
        policy: metrics
        for size, cap, policy, metrics in study._choices("\n".join(lines))
        if size == n and cap == byte_cap
    }


def test_signal_family_count_is_per_page_and_excludes_types_on_the_first_view():
    lines = ["deadline exceeded", "i/o timeout", "collector busy"] + ["ok"] * 10 + ["collector busy"]
    scores = _rows(lines)
    assert all(s["hidden"] == 1 and s["eligible"] == 1 for s in scores.values())
    assert scores["expand"]["found"] == 0
    assert scores["previous"]["found"] == 1
    assert scores["diverse"]["complete"] == 1
    assert scores["alarm"]["found"] == 0
    assert scores["expand"]["repeat"] == 5 and scores["previous"]["repeat"] == 0


def test_count_occurrences_not_unique_events_or_query_attempts():
    error = json.dumps({"message": "request complete", "http.resp.status": 500, "http.resp.took_ms": 180})
    lines = [
        error,
        error,
        json.dumps({"message": "error", "level": "info"}),
        json.dumps({"severity": "warning"}),
    ] + ["ok"] * 5
    scores = _rows(lines)
    assert scores["previous"]["failed_found"] == scores["previous"]["slow_found"] == 2
    assert scores["previous"]["alert_found"] == 1
    assert scores["alarm"]["failed_found"] == scores["alarm"]["slow_found"] == 0
    assert all(not s["hidden"] for s in scores.values())


def test_giant_candidate_cannot_exceed_budget_or_hide_the_cost_of_repeated_rows():
    lines = ["x" * 4100] + ["小"] * 5
    scores = _rows(lines, byte_cap=4096)
    assert scores["diverse"]["blank"] == scores["previous"]["blank"] == 1
    assert scores["expand"]["repeat"] == 5 and scores["expand"]["extra"] == 0
    assert scores["expand"]["bytes"] == 19


def test_original_display_limits_and_replayed_limits_are_different_denominators():
    full = page(limit=32)
    trimmed = page(limit=12)
    mixed = (
        trimmed[0],
        trimmed[1].replace("Total logs found", "- Container(s): Multiple containers\nTotal logs found"),
    )
    raw = record(("success", full), ("success", trimmed), ("success", mixed))
    before = deepcopy(raw)
    result = study._totals([raw])
    assert raw == before
    assert result["counts"] == {"calls": 3, "runs": 1, "nonempty": 3, "multi": 1, "retained": 2}
    choices = {(r["first_rows"], r["byte_cap"], r["original"]): r for r in result["conditions"]}
    assert choices[10, None, "all"]["results"]["previous"]["pages"] == 2
    assert choices[10, None, "omitted"]["results"]["expand"]["pages"] == 1
    assert choices[20, None, "all"]["results"]["expand"]["pages"] == 1
    assert (20, None, "omitted") not in choices
    text = json.dumps(result)
    for label in ("private", "frontend", "tool_call_id", "sequence", "LOG QUERY", "boutique", "2026-"):
        assert label not in text


def test_conflicting_archive_cannot_supply_extra_rows():
    raw = record(("success", page(limit=20)))
    raw["tool_calls"][0]["result"]["data"] = "private"
    assert study._totals([raw])["conditions"] == []


@pytest.mark.parametrize("change", ["truncated", "future", "inflated"])
def test_broken_planner_must_not_inflate_scores(monkeypatch, change):
    from dataclasses import replace

    plan = study.log_second_page.plan

    def fake(*args, **kwargs):
        item = plan(*args, **kwargs)
        if change == "truncated":
            return replace(item, first=())
        if change == "future":
            return replace(item, indexes=(0, 0))
        return replace(item, bytes=item.bytes + 1)

    monkeypatch.setattr(study.log_second_page, "plan", fake)
    with pytest.raises(ValueError):
        _rows(["test"] * 23)


def test_an_already_visible_marker_cannot_earn_credit_from_another_occurrence():
    result = _rows(["collector busy"] * 22)
    assert all(not s["hidden"] and not s["found"] for s in result.values())


def test_sensitive_error_and_overwrite_are_not_exported(tmp_path, capsys, monkeypatch):
    path = tmp_path / "study.json"

    def fail():
        raise ValueError("private text")

    monkeypatch.setattr(study, "audit", fail)
    with pytest.raises(SystemExit):
        study.main(["--out", str(path)])
    assert not path.exists() and "private" not in capsys.readouterr().err
    path.write_text("keep", encoding="utf8")
    with pytest.raises(SystemExit):
        study.main(["--out", str(path)])
    assert path.read_text(encoding="utf8") == "keep"
