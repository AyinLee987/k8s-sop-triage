"""The Pod selected for event and log evidence has to exhibit the selected branch."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_branch_replica_replay import APPS, BRANCHES, make, trial, waiting

from triage.agents import sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("branch", BRANCHES)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("code", [False, True])
def test_select_relevant_replica_before_restart_count(app, branch, reverse, mixed, code):
    decision, tools, events, logs, visible = trial(app, branch, reverse, mixed, code)
    assert events and logs and visible == code
    assert len(tools.runner.calls) == tools.budget.tool_calls == 3 + (branch == "crash")
    if not code and branch == "mount":
        assert decision.cause_category == "invalid_config_value" and decision.object["name"] == "app-config"
    if not code and branch == "image":
        assert "ErrImageNeverPull" in repr(decision.evidence) and "CrashLoopBackOff" not in repr(
            decision.evidence
        )


@pytest.mark.parametrize("reason", sorted(sop_steps.IMAGE_REASONS))
def test_other_image_states_also_select_the_image_replica(reason):
    cluster, target = make("api", "image")
    waiting(cluster.pods[target], reason)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    data = tools.overview()
    original = deepcopy(data)
    ab = sop_steps.find_abnormal(data)[0]
    assert ab.branch == "image" and ab.representative["name"] == target
    assert data == original


def test_within_a_branch_keep_the_previously_preferred_replica():
    cluster, target = make("worker", "image")
    peer = target[:-1] + "x"
    waiting(cluster.pods[peer], "ImagePullBackOff", 3)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    ab = sop_steps.find_abnormal(tools.overview())[0]
    assert ab.branch == "image" and ab.representative["name"] == peer
