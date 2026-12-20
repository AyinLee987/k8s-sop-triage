"""Paired interventions only after a rejected worker startup judgment."""

import json

import pytest
from fake_cluster import NS, FakeCluster
from sop_startup_pod_replay import POD, TARGET, citations
from sop_startup_recovery_replay import controls, reply_text, run, scene, verified

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("label, source, reply", list(controls()))
def test_only_eligible_rejections_may_change_with_identical_prompt_and_queries(label, source, reply):
    before, first, seen = run(source, reply, False)
    after, second, replay = run(source, reply, True)
    assert replay == seen and sorted(first.runner.calls) == sorted(second.runner.calls)
    assert first.budget.tool_calls == second.budget.tool_calls == (3 if source == "other_container" else 4)
    assert sum("logs" in a for a in first.runner.calls) == int(source != "other_container")
    assert first.budget.model_calls == second.budget.model_calls == 1
    assert not before.notes
    markers = [e for e in second.trace.events if e.get("name") == "startup_recovery"]
    if label in ("missing_citation", "false_clear"):
        assert before.diagnosis.status == "undetermined" and verified(after.diagnosis)
        assert after.notes == ["startup_recovery:" + label]
        assert len(markers) == 1 and markers[0]["reason"] == label
        assert set(markers[0]) == {"type", "name", "reason", "t"}
        for cite in citations("command"):
            assert cite in seen[0][-1]["content"]
    else:
        assert before == after and not markers
        if label == "already_correct":
            assert verified(before.diagnosis)
        else:
            assert after.diagnosis.status == "undetermined"


def _check(cluster, reply, budget=None):
    fake = FakeLLM([ChatResult(reply)])
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, budget or Budget())
    return CodeSopAgent(fake, recover_startup=True).diagnose("check", NS, tools)


@pytest.mark.parametrize("value", ["true", "false", None, 0, 1, {}])
def test_option_must_be_explicit_and_visible_in_configuration(value):
    assert "recover_startup" not in CodeSopAgent().describe()
    assert CodeSopAgent(recover_startup=True).describe()["recover_startup"] is True
    with pytest.raises(TypeError):
        CodeSopAgent(recover_startup=value)


@pytest.mark.parametrize(
    "field, value",
    [
        ("object", "Deployment/worker"),
        ("object", {**TARGET, "extra": "field"}),
        ("evidence", {}),
        ("evidence", None),
        ("evidence", [""] * 22),
        ("cause", "x" * 3001),
        ("unknowns", None),
        ("unknowns", ""),
        ("unknowns", ["uncertain"]),
        ("evidence", "unrelated"),
    ],
)
def test_no_lenient_conversion_or_silent_truncation_before_recovery(field, value):
    raw = {**json.loads(reply_text("none")), field: value}
    answer = _check(scene("command_path"), json.dumps(raw))
    assert answer.diagnosis.status == "undetermined" and not answer.notes


@pytest.mark.parametrize("attack", ["events", "other", "wrong_worker", "trim", "nonnumeric", "peer"])
def test_saturated_events_rollout_and_additional_replicas_do_not_enable_recovery(attack):
    cluster = scene("command_path")
    if attack in ("events", "other"):
        for _ in range(40):
            cluster._ev(
                POD if attack == "events" else POD + "-peer",
                "BackOff",
                "Back-off restarting failed container worker",
            )
    elif attack == "wrong_worker":
        cluster._ev(POD, "BackOff", "Back-off restarting failed container worker2")
    elif attack == "trim":
        cluster.prev_logs[POD].insert(0, "x" * 7000)
    elif attack == "nonnumeric":
        cluster.deploys["worker"]["spec"]["replicas"] = True
    elif attack == "peer":
        other = FakeCluster("healthy").pods[POD]
        other["metadata"]["name"] = POD + "-peer"
        cluster.pods[POD + "-peer"] = other
    result = _check(cluster, reply_text("clear"))
    assert result.diagnosis.status == "undetermined" and not result.notes


@pytest.mark.parametrize("reason", ["max_tool_calls", "max_model_calls"])
def test_budget_exhaustion_is_never_a_recoverable_proposal(reason):
    outcome = _check(scene("command_path"), reply_text("clear"), Budget(**{reason: 0}))
    assert outcome.stop_reason == reason and outcome.diagnosis.status == "budget_exhausted"
    assert not outcome.notes
