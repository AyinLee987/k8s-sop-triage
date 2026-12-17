"""In-memory cross-check of the two-page fixture grid and terminal criteria."""

import json
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest
import service_receipt_replay as lab
from test_decision_correction import _ARGS, _feed

from scripts import service_recovery_dispatch as trial
from triage import decision_correction


def _observe(ctx, name, mode, reverse):
    initial, pages = trial._inputs(name, mode)
    history = lab.cases._history(name, initial, reverse)
    guard = decision_correction.FieldCorrection([], policy="fields", **_ARGS)
    assert not _feed(guard, [], history[0])[0]
    edited, wire = _feed(guard, history[:3], trial.lab._inputs(name, False)[1])
    assert edited and wire == history[3]
    if mode in trial._TIMEOUT:
        assert len(pages) == 2
        lab._alter(history, "error_alone")
    else:
        fixture = {**initial, "endpointslices": pages}
        history[-1] = lab.cases._reply(wire["tool_calls"][0], fixture)
    note = guard.service_check(history, compacted=False)
    answer = json.loads(trial.lab._answer(name, history))
    return note, answer, {}


def test_read_failure_is_independent_of_the_first_page_and_service_facts(monkeypatch):
    monkeypatch.setattr(trial, "_observe", _observe)

    counts = Counter()
    for name in trial._SERVICES:
        for mode in trial._CASES:
            counts.update(trial._compare(None, name, mode))
    assert counts == {
        "cases": 33,
        "reads": 129,
        "requests": 99,
        "diagnostic": 12,
        "empty": 3,
        "nonempty": 18,
        "review": 21,
        "ready_ports_match": 3,
        "slice_port_difference": 3,
        "selector_difference": 3,
        "service_port_difference": 3,
    }


@pytest.mark.parametrize(
    "case", ["receipt", "invented", "early", "count", "trigger", "wrong_service", "state", "exposure"]
)
def test_check_complete_local_result_and_separate_terminal_answer(case):
    name = "cartservice"
    note, answer, _ = _observe(None, name, "partial_match", True)
    if case == "receipt":
        note["receipt"] = "diagnostic"
    elif case == "invented":
        note["basis"] = [1, 2]
    elif case == "early":
        note["through_turn"] = 1
    elif case == "count":
        note["ready_ports"]["matched"] = True
    elif case == "trigger":
        note["trigger"] = 3
    elif case == "wrong_service":
        answer["service"] = "other"
    elif case == "state":
        answer["configuration"] = "matched"
    else:
        note["raw"] = "private"
    with pytest.raises(ValueError):
        trial._score(name, "partial_match", note, answer)


@pytest.mark.parametrize("fault", ["partial", "reads", "processed", "error", "request"])
def test_simulated_page_failure_cannot_look_like_success_or_execute_an_unknown_query(fault, monkeypatch):
    name = "cartservice"
    _, pages = trial._inputs(name, "timeout_match")
    seen = []

    def capture(*args, fail_second):
        seen.append(deepcopy(args))
        assert fail_second is True
        return json.dumps(
            {
                "matches_found": 0,
                "results": [{}] if fault == "partial" else [],
                "stderr": "other error" if fault == "error" else "synthetic read timeout",
                "total_items_processed": 0 if fault == "processed" else 1,
            }
        ), 1 if fault == "reads" else 2

    monkeypatch.setattr(trial.backend.paged, "_capture", capture)
    params = trial.backend.queries._compact(trial.lab._fixed(name, "retry", True))
    if fault == "request":
        params["jq_expr"] = "other"
    with pytest.raises(ValueError):
        trial._retry(SimpleNamespace(template=None, folder=None), name, pages, params, True)
    assert len(seen) == int(fault != "request")
