"""Synthetic, single-Pod review. No model, benchmark transcript or user command execution."""

import json
from copy import deepcopy
from datetime import datetime
from itertools import pairwise
from statistics import median

import pytest
from test_checkout_intervals import trace

from scripts import checkout_timing_trial as trial
from triage import checkout_intervals
from triage import checkout_timing_review as audit

KEEP = {"first": [], "replace": [], "report": None}


@pytest.mark.parametrize("code", trial.CASES)
def test_rendered_input_and_existing_analyzer_recover_each_order(code):
    events = trial.events(code)
    evidence = audit.prepare(events, cutoff_us=trial.CUTOFF)
    full = checkout_intervals.analyze(trace({"frontend": events}))
    assert full["state"] == "observed" and not full["discarded_calls"]
    assert len(full["samples"]) == len(evidence.rows) == 23
    rendered = trial.packet(code).splitlines()[-69:]
    assert all(s.startswith(f"{i} ") for i, s in enumerate(rendered, 1))
    ticks = {}
    for line in rendered:
        ref, tick, req, session, text = line.split(" ", 4)
        ticks[int(ref)] = (datetime.strptime(tick, "%H:%M:%S.%f"), req, session, text)
    outputs = []
    intervals = []
    for a, b, gap in evidence.rows:
        start, x, y, placing = ticks[a]
        end, u, v, placed = ticks[b]
        assert placing == "placing order" and placed == "order placed" and a < b
        assert (x, y) == (u, v)
        delta = end - start
        assert gap == delta.seconds * 1000000 + delta.microseconds
        outputs.append(gap)
        intervals.append((start, end))
    assert median(outputs) == trial.CASES[code][1]
    assert outputs == [round(1000 * s["placing_to_placed_ms"]) for s in full["samples"]]
    assert any(a.second != b.second for a, b in intervals)
    assert any(end > later for (_, end), (later, _) in pairwise(intervals))
    assert "Q" not in repr(evidence) and "2026-" not in repr(evidence)


@pytest.fixture
def run():
    evidence = audit.prepare(trial.events("L8"), cutoff_us=trial.CUTOFF)
    return evidence, [list(t) for t in evidence.rows], evidence.expected()


@pytest.mark.parametrize(
    "damage",
    [
        "order",
        "clock",
        "failed",
        "missing",
        "retry",
        "session",
        "duration",
        "resource",
        "even",
        "cutoff",
        "precision",
    ],
)
def test_unclear_ledger_never_grounds_a_claim(damage):
    raw = trial.events("T6")
    done = next(r for r in raw if r["message"] == "request complete")
    if damage == "order":
        raw.reverse()
    elif damage == "clock":
        raw[0]["timestamp"] = raw[-1]["timestamp"]
    elif damage == "failed":
        done["http.resp.status"] = 500
    elif damage == "missing":
        raw.pop()
    elif damage == "retry":
        raw[0]["message"] = "retry"
    elif damage == "session":
        done["session"] = "other"
    elif damage == "duration":
        done["http.resp.took_ms"] = 0
    elif damage == "resource":
        raw[1]["http.req.path"] = "/else"
    elif damage == "even":
        raw = [r for r in raw if r["http.req.id"] != done["http.req.id"]]
    elif damage == "precision":
        raw[0]["timestamp"] = raw[0]["timestamp"][:-1] + "001Z"
    with pytest.raises(ValueError):
        audit.prepare(raw, cutoff_us=True if damage == "cutoff" else 123)


def test_false_success_from_sorting_bad_input_is_localized_and_not_credited(run):
    e, rows, report = run
    lo = min(rows, key=lambda r: r[2])
    hi = max(rows, key=lambda r: r[2])
    good = deepcopy([lo, hi])
    lo[2] -= 1
    hi[1] = lo[1]
    hi[2] += 1
    first = [f"end:{hi[0]}", f"us:{lo[0]}"]
    entry = audit.evaluate(e, rows, report, KEEP)
    assert entry["before"]["action_correct"] and entry["before"]["median_correct"]
    assert not entry["before"]["ok"] and entry["missed"] == 2
    fixed = audit.evaluate(e, rows, report, dict(KEEP, first=first, replace=good))
    assert fixed["hits"] == 2 and fixed["located_and_repaired"]
    lucky = audit.evaluate(e, rows, report, dict(KEEP, first=first[1:], replace=good))
    assert lucky["repaired"] and not lucky["located"] and lucky["missed"] == 1


def test_downstream_error_from_wrong_interval_is_not_another_first(run):
    e, rows, _ = run
    middle = next(r for r in rows if r[2] == trial.CUTOFF)
    old = middle.copy()
    middle[2] -= 1
    claim = {"median_us": trial.CUTOFF - 1, "investigate": False}
    result = audit.evaluate(e, rows, claim, dict(KEEP, first=[f"us:{old[0]}"], replace=[old]))
    assert result["before"]["median_given_rows"] and result["before"]["action_given_median"]
    assert not result["before"]["action_correct"] and result["located"] and not result["repaired"]
    assert result["after"]["first"] == ["median_us"]


@pytest.mark.parametrize("wrong", ["median_us", "investigate"])
def test_report_only_and_threshold_equality(run, wrong):
    e, rows, report = run
    assert report == {"median_us": 200000, "investigate": True}
    claim = report | {"investigate": False}
    if wrong == "median_us":
        claim["median_us"] -= 1
    result = audit.evaluate(e, rows, claim, dict(KEEP, first=[wrong], report=report))
    assert result["before"]["first"] == [wrong] and result["located_and_repaired"]
    reverse = audit.evaluate(e, rows, report, dict(KEEP, first=[wrong], report=claim))
    assert reverse["extra"] == 1 and reverse["regressed"] and not reverse["located"]


@pytest.mark.parametrize("bad", [None, [], True, [[1, 2, True]], [[1, 2, 1]] * 23])
def test_incomplete_or_unusable_drafts_do_not_supply_a_natural_error(run, bad):
    e, rows, report = run
    assert audit.evaluate(e, bad, report, KEEP) == {"state": "unreadable_draft"}
    assert audit.evaluate(e, rows, {"median_us": True, "investigate": 1}, KEEP) == {
        "state": "unreadable_draft"
    }


@pytest.mark.parametrize(
    "bad",
    [
        {},
        None,
        dict(KEEP, first=["end:99"]),
        dict(KEEP, first=["median_us"] * 2),
        dict(KEEP, replace=[[99, 2, 3]]),
        dict(KEEP, replace=[[1, 2, 3]] * 2),
    ],
)
def test_damaged_review_keeps_first_separate(run, bad):
    e, rows, report = run
    result = audit.evaluate(e, rows, report, bad)
    assert result["state"] == "unreadable_review" and result["before"]["ok"]


def test_outcome_binding_requires_frozen_prompts_and_all_stages():
    result = {"frozen": trial.freeze(), "rows": {}, "report": {}, "review": {}}
    for name in trial.CASES:
        e = audit.prepare(trial.events(name), cutoff_us=trial.CUTOFF)
        result["rows"][name] = [list(r) for r in e.rows]
        result["report"][name] = e.expected()
        result["review"][name] = KEEP
    full = trial.score(json.loads(json.dumps(result)))
    assert full["counts"]["before_ok"] == full["counts"]["after_ok"] == 3
    assert full["counts"]["initial_errors"] == full["counts"]["located"] == 0
    result["frozen"]["review"] = "edited"
    with pytest.raises(ValueError):
        trial.score(result)
    result["frozen"] = trial.freeze()
    del result["report"]["L8"]
    with pytest.raises(ValueError):
        trial.score(result)
