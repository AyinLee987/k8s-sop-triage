"""Synthetic R152 positions. No access to the private learning cohort."""

from copy import deepcopy

import pytest
from test_drift_error_scope import _ERROR, _time
from test_endpoint_query import BAD_IP, IP, query
from test_query_comparison import DENIED, entry
from test_tool_localization_query import _raw

from scripts import checkout_review_steps as steps


def test_real_parser_reversed_receipts_preserve_dispatch_and_tied_timing():
    raw = _raw([_time(), query(IP, err=BAD_IP), entry(error=DENIED)], [_time()])
    for i in (0, 3):
        raw["tool_calls"][i]["result"].update(error=_ERROR, data=None)
    raw["messages"][3:6] = reversed(raw["messages"][3:6])
    raw["tool_calls"].reverse()
    original = deepcopy(raw)
    history = raw["messages"]
    report, scope = steps.drift_error_scope._reconcile(history, raw["tool_calls"])
    actions = steps.decision_drift.verified_actions(report)
    assert steps._project(history, scope, actions[::-1]) == {
        "terminal": 3,
        "first": 1,
        "issued": [1, 2],
        "verified": [1, 2],
        "kinds": ["literal_log_time", "address_index"],
        "all": 3,
    }
    assert original == raw


@pytest.fixture
def batch():
    history = [
        {"role": "assistant", "tool_calls": [{}, {}]},
        {"role": "assistant", "tool_calls": [{}]},
        {"role": "assistant"},
    ]
    action = {
        "turn": 2,
        "issued": 3,
        "kind": "container_index",
        "verified_by": "reply",
        "verified_from": 3,
    }
    return history, {"decisions": 3, "calls": 3}, [action]


def test_last_reply_can_first_be_verified_at_handoff(batch):
    assert steps._project(*batch) == {
        "terminal": 3,
        "first": 2,
        "issued": [3],
        "verified": [3],
        "kinds": ["container_index"],
        "all": 1,
    }


def test_answer_alone_is_not_a_tool_action(batch):
    batch[2][0].update(issued=None, turn=3, kind="median_conflict", verified_by="draft")
    assert steps._project(*batch) == {
        "terminal": 3,
        "first": None,
        "issued": [],
        "verified": [],
        "kinds": [],
        "all": 0,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"issued": None},
        {"issued": True, "turn": 1, "verified_from": 2},
        {"issued": 3.0},
        {"issued": 0},
        {"issued": 4},
        {"issued": 1},
        {"turn": 2.0},
        {"turn": 3},
        {"verified_by": "draft", "verified_from": 2},
        {"verified_by": "other"},
        {"verified_from": 3.0},
        {"verified_from": 2},
        {"verified_from": 4},
        {"kind": "unknown"},
        {"kind": "other"},
        {"kind": "metadata_path"},
        {"kind": "median_conflict"},
    ],
)
def test_bad_action_location_or_proof_rejected(batch, change):
    batch[2][0].update(change)
    with pytest.raises(ValueError):
        steps._project(*batch)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda h, s, a: h.append({"role": "tool"}),
        lambda h, s, a: h[-1].update(tool_calls=[{}]),
        lambda h, s, a: h[0].update(tool_calls=[]),
        lambda h, s, a: s.update(decisions=3.0),
        lambda h, s, a: s.update(decisions=4),
        lambda h, s, a: s.update(calls=2),
        lambda h, s, a: a[0].pop("issued"),
        lambda h, s, a: a.append(a[0].copy()),
        lambda h, s, a: a.append({**a[0], "kind": "address_index"}),
    ],
)
def test_ambiguous_batch_rejected(batch, mutate):
    mutate(*batch)
    with pytest.raises(ValueError):
        steps._project(*batch)


@pytest.fixture
def cohort(monkeypatch):
    rows = []
    for i, name in enumerate(steps.trajectory_cost.FILES):
        count = 2 if i < 3 else int(i < 18)
        row = {
            "terminal": 20 - int(i < 5),
            "first": 1 if count else None,
            "issued": list(range(1, count + 1)),
            "verified": [1] * count,
            "kinds": ["invalid_arguments"] * count,
            "all": (2 + int(i < 4)) if count else 0,
        }
        rows.append((name.removesuffix(".json"), row, []))
    monkeypatch.setattr(steps.redecision, "histories", lambda: iter(rows))
    monkeypatch.setattr(
        steps.drift_error_scope,
        "_reconcile",
        lambda *_: ({"events": [], "syntax": []}, {}),
    )
    monkeypatch.setattr(steps, "_project", lambda row, *_: row)
    return rows


def test_pinned_denominators(cohort):
    assert steps.positions() == {case: row for case, row, _ in cohort}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rows: rows.pop(),
        lambda rows: rows.append(rows[0]),
        lambda rows: rows.__setitem__(0, ("elsewhere", {}, [])),
        lambda rows: rows[0][1].update(first=None),
        lambda rows: rows[0][1].update(terminal=20),
        lambda rows: rows[0][1].update(issued=[1]),
        lambda rows: rows[0][1].update(all=2),
    ],
)
def test_missing_duplicate_foreign_or_shifted_cohort_rejected(cohort, mutate):
    mutate(cohort)
    with pytest.raises(ValueError):
        steps.positions()
