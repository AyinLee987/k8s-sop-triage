"""A missing last container ID is not a generic log failure, timeout, or evidence of no past activity."""

from copy import deepcopy
from dataclasses import replace

import pytest
from fake_cluster import NS
from sop_previous_replay import ERROR, HELD, POD, SUPPORTED, previous, run, session
from sop_startup_pod_replay import TARGET, citations

from triage import previous_log
from triage.agents import sop_steps, worker_startup


@pytest.mark.parametrize("case", [*HELD, *SUPPORTED])
@pytest.mark.parametrize("model", [False, True])
def test_previous_lookup_must_be_explicit_and_tied_to_the_same_container(case, model):
    answer, tools, seen = run(case, model)
    assert tools.budget.model_calls == len(seen) == int(model)
    assert tools.budget.tool_calls == len(tools.runner.calls) == 4
    assert sum("--previous" in cmd for cmd in tools.runner.calls) == 1
    if case in SUPPORTED:
        assert answer.status == "root_cause_found" and answer.cause_category == "wrong_command"
        assert answer.object == TARGET and answer.evidence == citations("start_error")
        assert ERROR not in repr((tools.trace.events, tools._cache, seen, answer))
    else:
        assert answer.status == "undetermined" and answer.unknowns


@pytest.mark.parametrize(
    "case, reason",
    [
        ("denied", "forbidden"),
        ("timeout", "timeout"),
        ("connection", "kubectl_failed"),
        ("other_container", "kubectl_failed"),
        ("too_large", "unverified_logs"),
    ],
)
def test_previous_read_failure_remains_visible_without_an_unverified_message(case, reason):
    tools = session(case)
    ab = sop_steps.find_abnormal(tools.overview())[0]
    data = sop_steps.collect_branch_evidence(tools, ab)
    assert data["previous_logs"] == {"error": reason} and data["log_gap"]
    assert not worker_startup.evidence(ab, data, NS)


@pytest.mark.parametrize(
    "patch",
    [
        {"previous": 1},
        {"previous": False},
        {"pod": POD + "-other"},
        {"container": "api"},
        {"error": "timeout"},
        {"truncated": True},
        {"lines": []},
        {"other": False},
        {"error": "forbidden"},
    ],
)
def test_downstream_rechecks_the_lookup_without_accepting_conflicting_fields(patch):
    tools = session("exact")
    ab = sop_steps.find_abnormal(tools.overview())[0]
    data = sop_steps.collect_branch_evidence(tools, ab)
    assert worker_startup.evidence(ab, data, NS)
    data["previous_logs"].update(patch)
    before = deepcopy(data)
    assert not worker_startup.evidence(ab, data, NS) and data == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("ok", True),
        ("code", True),
        ("code", 1.0),
        ("timed_out", True),
        ("stderr", ERROR + "\r"),
        ("stderr", ERROR + "\x00"),
        ("stderr", ERROR + "\n\n"),
        ("stderr", ERROR + " "),
    ],
)
def test_reject_near_matches_and_wrong_request(field, value):
    result = previous("exact")
    assert not previous_log.classify(replace(result, **{field: value}), POD, True)
    assert not previous_log.classify(result, POD, False)
    assert not previous_log.classify(result, POD, 1)
    assert not previous_log.classify(result, POD + "-peer", True)
