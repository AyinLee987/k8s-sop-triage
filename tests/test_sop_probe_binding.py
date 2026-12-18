"""Probe configuration claims must be about one concrete API Pod and its own container."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_probe_binding_replay import UID, cases, make, pair

from triage.agents import probe_check, sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("case,change,group", list(cases()))
def test_event_owner_container_and_clock_are_all_required(case, change, group):
    code, rule, text, tools, checks = pair(case, make(case, change))
    good = group == "valid"
    assert ("探针核对" in text) == good
    for decision in (code, rule):
        assert (decision.cause_category == "probe_misconfigured") == good
        assert (decision.status == "undetermined") != good
    assert UID not in repr((code, rule, text, tools.trace.events, checks.trace.events))
    assert "spec.containers{sidecar}" not in text
    if group == "warning":
        assert "Unhealthy" not in text
    if group == "killing":
        assert "Killing" not in text


@pytest.mark.parametrize("change", ["pod", "instance", "container", "namespace", "error", "truncated", "time"])
def test_recheck_when_directly_given_a_modified_receipt(change):
    tools = ReadOnlyTools(FakeRunner(make("api_readiness_path", "bound").handle), NS, Budget())
    ab = sop_steps.find_abnormal(tools.overview())[0]
    evidence = sop_steps.collect_branch_evidence(tools, ab)
    copy = deepcopy(evidence)
    events = copy["events"]
    event = events["events"][0]
    if change == "pod":
        copy["pod"]["instance"] = event["instance"] = "0" * 64
    elif change == "instance":
        del event["instance"]
    elif change == "container":
        event["other_container"] = True
    elif change == "time":
        del event["time"]
    else:
        events[change] = True
    assert not probe_check.evidence(ab, copy, NS)
    assert probe_check.evidence(ab, evidence, NS)
