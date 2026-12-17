"""The runtime branch needs an affirmative, ordered configuration comparison."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_redis_event_replay import tools_for
from sop_redis_file_replay import FILES, GOOD, WIRING, fixture, run

from triage.agents import redis_auth_review as review
from triage.agents import sop_steps


@pytest.mark.parametrize("case", [*FILES, *WIRING, *GOOD, "after"])
@pytest.mark.parametrize("api", [False, True])
def test_missing_or_reordered_is_not_a_match(case, api):
    got = run(case, api)
    assert not got["server_greeting"]
    assert got["claims"] == int(case in GOOD or case == "after")
    assert got["runtime"] == got["same"] == int(case in GOOD)
    assert got["file"] == int(case == "after")
    assert got["unknown"] == int(case in (*FILES, *WIRING))


def _view():
    tools = tools_for(fixture("plain", False))
    return sop_steps.follow_dependency(tools, tools.overview())


@pytest.mark.parametrize("receipt", ["workload", "configmap"])
@pytest.mark.parametrize(
    "changes", [{"error": "failure"}, {"namespace": "other"}, {"name": "other"}, {"truncated": True}]
)
def test_incomplete_or_unrelated_objects_are_not_prerequisites(receipt, changes):
    dep = _view()
    dep[receipt].update(changes)
    assert review.file_diagnosis(dep, NS).status == "undetermined"


@pytest.mark.parametrize(
    "changes",
    [
        {"clipped_keys": ["redis.conf"]},
        {"clipped_keys": "redis.conf"},
        {"data": []},
        {"data": {"redis.conf": False}},
    ],
)
def test_bad_configmap_receipts_are_not_an_exact_match(changes):
    dep = _view()
    dep["configmap"].update(changes)
    before = deepcopy(dep)
    assert review.file_basis(dep, NS) == "file_gap"
    assert review.file_diagnosis(dep, NS).status == "undetermined"
    assert dep == before


def test_recheck_original_warning_and_preserve_uncertainty():
    dep = _view()
    dep["probe_auth_failures"] = ["untrusted"]
    d = review.file_diagnosis(dep, NS)
    assert d.status == "root_cause_found" and d.unknowns
    assert "怀疑" in d.cause and "untrusted" not in str(d)
    assert "Pod/redis-0" in d.evidence[0] and "AUTH failed" in d.evidence[0]
    dep["events"]["events"] = []
    assert review.file_diagnosis(dep, NS).status == "undetermined"
