"""An authentication failure and a template do not prove a Secret rotation on a different Pod source."""

from __future__ import annotations

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_redis_clear_replay import EXITS, WRONG, script
from sop_redis_event_replay import tools_for
from sop_redis_source_replay import MARKER, VIEWS, setup
from sop_redis_source_review import CHANGED, CONTROLS, measure

from triage.agents import CodeSopAgent, redis_auth_review
from triage.llm import FakeLLM
from triage.schema import Diagnosis


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("mode", (*CHANGED, *CONTROLS))
def test_rule_and_model_review_only_verified_typed_differences_on_the_affected_replica(view, mode):
    row = measure(view, mode)
    assert row["rule_runs"] == 1 and row["pairs"] == len(EXITS)
    assert row["rule_held"] == row["rule_target"] == int(mode in CHANGED)
    assert row["changed"] == row["held"] == row["target"] == row["rule_held"] * len(EXITS)
    assert row["secret"] == row["pairs"] - row["held"]


@pytest.mark.parametrize("mode", CHANGED)
@pytest.mark.parametrize("route", EXITS)
def test_retains_the_exit_and_exposes_no_user_value_or_reference(mode, route):
    cluster, pod = setup("api", mode)
    tools = tools_for(cluster)
    proposal = {**WRONG, "evidence": [MARKER], "cause": MARKER}
    result = CodeSopAgent(FakeLLM(script(route, proposal)), review_redis_auth=True).diagnose("check", NS, tools)
    answer = result.diagnosis
    assert answer.status == "undetermined" and answer.object is None and len(answer.evidence) == 1
    assert answer.evidence[0].startswith("Pod/" + pod + " ") and MARKER not in repr(result)
    assert "redis_source_review" in result.notes
    assert ("free_investigation" in result.notes) == (route != "direct")
    (item,) = [e for e in tools.trace.events if e.get("name") == "redis_source_review"]
    assert item["phase"] == ("branch" if route == "direct" else "free")
    assert MARKER not in repr(item)


@pytest.mark.parametrize(
    "change",
    [
        {"object": {"kind": "Secret", "name": "other"}},
        {"object": {"kind": "Secret", "name": "redis-auth", "namespace": "other"}},
        {"object": {"kind": "Deployment", "name": "worker"}},
        {"status": "undetermined"},
        {"status": "budget_exhausted"},
        {"cause_category": "dependency_config_error"},
        {"cause_category": "other"},
    ],
)
def test_does_not_consume_an_unrelated_verdict(change):
    cluster, pod = setup("branch", "key")
    view = tools_for(cluster).overview()
    proposal = Diagnosis.from_any({**WRONG, **change})
    original = deepcopy((proposal, view))
    assert redis_auth_review.source_check(proposal, NS, view, (pod,)) is None
    assert (proposal, view) == original


@pytest.mark.parametrize(
    "damage", ["wrong_template", "moved", "multi", "duplicate", "scope", "truncated", "broken"]
)
def test_same_scope_and_membership_still_required_at_the_exit(damage):
    cluster, name = setup("branch", "name")
    view = tools_for(cluster).overview()
    pod = next(p for p in view["pods"] if p["name"] == name)
    proposal = Diagnosis.from_any(WRONG)
    assert redis_auth_review.source_check(proposal, NS, view, (name,))
    if damage == "wrong_template":
        pod["redis_password_difference"]["template"] = "other_reference"
    elif damage == "moved":
        pod["owner"] = "ReplicaSet/other-rev"
    elif damage == "multi":
        pod["containers"].append({"name": "other"})
    elif damage == "duplicate":
        view["pods"].append(deepcopy(pod))
    elif damage == "scope":
        view["namespace"] = "other"
    elif damage == "truncated":
        view["truncated"] = True
    else:
        pod["redis_password_difference"]["extra"] = True
    assert not redis_auth_review.source_check(proposal, NS, view, (name,))
