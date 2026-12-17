"""Only a verified pair can challenge the new-only rotation premise."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_redis_clear_replay import EXITS, WRONG
from sop_redis_event_replay import tools_for
from sop_redis_peer_replay import CONTROLS, NEW, OLD, PAIRS, SECOND, event, fixture, run

from triage.agents import redis_peer, sop_steps
from triage.schema import Diagnosis


@pytest.mark.parametrize("case", PAIRS)
@pytest.mark.parametrize("route", EXITS)
def test_earlier_and_new_api_failed_together(case, route):
    row = run(case, route, False)
    assert row["saw_both"] == row["rule_hold"] == row["base_secret"] == row["hold"] == row["cited"] == 1
    assert not row["secret"] and not row["rule_secret"]


@pytest.mark.parametrize("case", [*CONTROLS, *PAIRS])
def test_no_unsupported_pair_or_unrequested_supplemental_reads(case):
    row = run(case, "direct", case in PAIRS)
    assert row["saw_both"] == int(case not in PAIRS)
    assert row["secret"] == row["rule_secret"] == 1 and not row["hold"]


def _sample():
    cluster = fixture("same")
    cluster.logs[OLD] = [event(extra="synthetic-private")]
    tools = tools_for(cluster)
    overview = tools.overview()
    app = sop_steps.collect_app_logs(tools, overview)
    return Diagnosis.from_any(WRONG), overview, app


def test_specific_citations_no_raw_payload_or_mutations():
    proposal, view, app = _sample()
    original = deepcopy((proposal, view, app))
    d = redis_peer.from_samples(proposal, NS, view, app)
    assert len(d.evidence) == 2 and d.status == "undetermined" and d.unknowns
    assert OLD in d.evidence[0] and NEW in d.evidence[1]
    assert SECOND not in str(d) and "synthetic-private" not in str(d)
    assert original == (proposal, view, app)


@pytest.mark.parametrize(
    "damage",
    [
        "namespace",
        "clipped",
        "stale_clock",
        "owner",
        "duplicate",
        "workload",
        "missing_peer",
        "wrong_ns",
        "other",
        "category",
        "status",
        "alias",
    ],
)
def test_scope_and_input_integrity(damage):
    proposal, view, app = _sample()
    old = next(p for p in view["pods"] if p["name"] == OLD)
    if damage == "namespace":
        view["namespace"] = "different"
    elif damage == "clipped":
        view["truncated"] = True
    elif damage == "stale_clock":
        del old["containers"][0]["running_since"]
    elif damage == "owner":
        old["owner"] = "ReplicaSet/api-bbbb"
    elif damage == "duplicate":
        view["pods"].append({**old, "owner": "ReplicaSet/api-old"})
    elif damage == "workload":
        view["workloads"].append({"kind": "Deployment", "name": "api"})
    elif damage == "missing_peer":
        app["logs"]["Deployment/api"]["pods"].remove(OLD)
    elif damage == "wrong_ns":
        proposal.object = {**proposal.object, "namespace": "other"}
    elif damage == "category":
        proposal.cause_category = "other"
    elif damage == "status":
        proposal.status = "undetermined"
    elif damage == "alias":
        sample = app["logs"]["Deployment/api"]
        sample["lines"] = [
            f"[{OLD}] " + event(ts="different") if ln.startswith(f"[{OLD}]") else ln for ln in sample["lines"]
        ]
    else:
        proposal.object = {"kind": "Secret", "name": "other"}
    assert redis_peer.from_samples(proposal, NS, view, app) is None
