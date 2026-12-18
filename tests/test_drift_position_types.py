"""Coordinates must survive JSON transport without booleans or floats passing as integers."""

import json
from copy import deepcopy

import pytest
from test_catalog_answer import draft, live
from test_decision_drift import _requests
from test_decision_series import EXACT, _pending, root
from test_drift_first_issue import _request
from test_drift_stream_replay import _OFFLINE, _steps
from test_log_filter_guard import CONFLICT
from test_table_dispatch import _prefix, _reduced, _service

from scripts import decision_drift as cli
from scripts import drift_stream_replay as replay
from triage import decision_drift


@pytest.mark.parametrize(
    "scenario,collection,key",
    [
        ("log", "events", "turn"),
        ("log", "first", "issued"),
        ("log", "first_issue", "turn"),
        ("table", "gaps", "prior"),
        ("syntax", "syntax", "line"),
        ("draft", "terminal", "prior"),
        ("draft", "terminal", "source_visible"),
        ("median", "events", "rank"),
        ("median", "first_issue", "median_ms"),
    ],
)
def test_prefix_proof_rejects_type_change_in_only_one_copy(scenario, collection, key):
    messages = {
        "log": [_requests(("a", CONFLICT))],
        "table": _prefix([_service()], [_reduced()]),
        "syntax": [_request('{"a":}')],
        "draft": [*live(), draft()],
        "median": [_pending(root(explains=EXACT))],
    }[scenario]
    report = json.loads(json.dumps(decision_drift.locate(messages, compacted=False)))
    cli._check_steps(messages, report)
    row = report[collection] if collection == "terminal" else report[collection][0]
    old = row[key]
    if key == "prior":
        assert old[0] == 1
        old[0] = True
    else:
        assert type(old) is int
        row[key] = True if old == 1 else float(old)
    with pytest.raises(ValueError):
        cli._check_steps(messages, report)


@pytest.mark.parametrize(
    "damage",
    ["turn", "turns", "terminal", "events", "gaps", "syntax", "seen_issue", "first", "out_of_range", "zero"],
)
def test_stream_checks_positions_even_when_filtered_by_turn(damage):
    steps = _steps()
    expected = deepcopy(_OFFLINE)
    expected["terminal"] = {"turn": 3, "prior": [1]}
    steps[-1][0]["terminal"] = deepcopy(expected["terminal"])
    issue = {"turn": 1, "issued": 1, "line": 1}
    expected.update(syntax=[dict(issue)], first_issue=[dict(issue)])
    for current, _ in steps:
        current["syntax"] = [dict(issue)] if current["turn"] == 1 else []
        current["seen_issue"] = [dict(issue)]
    assert replay.check(steps, expected)["decisions"] == 3
    if damage == "turn":
        steps[0][0]["turn"] = True
    elif damage == "turns":
        expected["turns"] = 3.0
    elif damage == "terminal":
        steps[-1][0]["terminal"]["prior"][0] = True
    elif damage == "first":
        steps[1][1][0]["issued"] = 2.0
    elif damage == "events":
        steps[1][0]["events"][0]["issued"] = 2.0
    elif damage in ("out_of_range", "zero"):
        expected["events"].append({"turn": 4 if damage == "out_of_range" else 0, "issued": 7})
    else:
        steps[0][0][damage][0]["turn"] = True
    with pytest.raises(ValueError):
        replay.check(steps, expected)
