"""Free investigation must not erase worker evidence gaps without verifiable additional facts."""

import pytest
from fake_cluster import NS
from sop_worker_sampling_replay import CAUSE, NAMES, SETTING, SYMPTOM, cluster_for
from sop_worker_submission_replay import (
    CLAIMS,
    INCOMPLETE,
    PATHS,
    call,
    conclusion,
    trial,
)

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("mode", INCOMPLETE)
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("claim", CLAIMS)
def test_incomplete_evidence_holds_across_all_submissions(mode, path, claim):
    result, tools = trial(mode, path, claim)
    d = result.diagnosis
    assert d.status == "undetermined" and d.unknowns and not d.object
    assert ("worker_delay_review" in result.notes) == (path != "direct")
    assert ("free_investigation" in result.notes) == (path != "direct")
    assert tools.budget.duplicate_calls == int(path == "cache")
    assert result.stop_reason == ("answered_without_tool" if path == "text" else "submitted")


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("claim", [*CLAIMS, "wrong"])
def test_verified_delay_needs_original_log_and_exact_setting(path, claim):
    result, _ = trial("rotate", path, claim)
    d = result.diagnosis
    if claim == "delay":
        assert d.cause_category == CAUSE and d.object["name"] == "worker"
        assert SETTING in d.evidence and NAMES[0] in d.evidence[0]
    else:
        assert d.status == "undetermined"


@pytest.mark.parametrize("claim", CLAIMS)
def test_baseline_investigation_also_keeps_the_gap(claim):
    result, _ = trial("started", "investigate", claim)
    assert result.diagnosis.status == "undetermined" and "worker_delay_review" in result.notes


def free_result(reply, extra=None):
    cluster = cluster_for("rotate", 0)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    script = [ChatResult('{"status":"undetermined"}')]
    if extra:
        script.append(extra)
    script.append(call("submit_diagnosis", reply))
    return CodeSopAgent(FakeLLM(script)).diagnose(SYMPTOM, NS, tools)


def test_new_worker_receipt_prevents_blind_reuse_of_previous_verification():
    extra = call("get_logs", {"pod": NAMES[0], "tail": 61})
    result = free_result(conclusion("delay"), extra)
    assert result.diagnosis.status == "undetermined"
    assert "自由排查" in result.diagnosis.unknowns[0]


@pytest.mark.parametrize("status", ["undetermined", "budget_exhausted", "root_cause_found"])
def test_do_not_promote_abstentions_or_rewrite_unrelated_claims(status):
    reply = {"status": status, "cause_category": "other", "evidence": ["separate observation"]}
    result = free_result(reply)
    assert "worker_delay_review" not in result.notes and result.diagnosis.status == status
    assert result.diagnosis.evidence == reply["evidence"]
