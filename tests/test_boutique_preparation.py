"""Synthetic cold-start probes. A failed preparation must stop before any fault."""

import json

import pytest

from triage.boutique import AMBIENT_DEPLOYMENTS, BOUTIQUE_DEPLOYMENTS
from triage.kube import FakeRunner, KubeResult
from triage.lifecycle import (
    AMBIENT_MANIFEST,
    BoutiqueLifecycle,
    EnvironmentError_,
    StepLog,
)

MARKER = ["synthetic-fault"]
OLD = {"metadata": {"name": "old"}, "spec": {"replicas": 0}}
LIVE = {"metadata": {"name": "live"}, "spec": {"replicas": 1}}
RESTART = {"kubectl.kubernetes.io/restartedAt": "synthetic"}


def _deployment(name):
    annotations = RESTART if name == "redis-cart" else {}
    return {
        "metadata": {"name": name},
        "spec": {"replicas": 1, "template": {"metadata": {"annotations": annotations}}},
        "status": {"readyReplicas": 1},
    }


def _exercise(bank, *, ambient=None, corrupt=None, fail_at=None, blocked=False):
    if ambient is None:
        ambient = AMBIENT_DEPLOYMENTS if bank == 4 else AMBIENT_DEPLOYMENTS[-1:]

    def handle(args):
        nonlocal ambient
        if len(k.calls) == fail_at:
            return KubeResult(False, "", "synthetic failure", 1)
        if args[:2] == ["delete", "-f"]:
            ambient = ()
        if args[2:4] in (["get", "deployments"], ["get", "replicasets"]):
            assert args[-2:] == ["-o", "json"]
            if corrupt and args[3] == corrupt[0]:
                return KubeResult(True, corrupt[1])
            items = [_deployment(n) for n in BOUTIQUE_DEPLOYMENTS + ambient]
            return KubeResult(True, json.dumps({"items": items if args[3] == "deployments" else [OLD, LIVE]}))
        return KubeResult(True, "Online Boutique" if "--raw" in args else "")

    k = FakeRunner(handle)
    lc = BoutiqueLifecycle(k, "/synthetic")
    lc.health_problems = list
    log = StepLog()
    scenario = {"bank": bank, "inject": [{"kubectl": MARKER}]}
    if blocked:
        with pytest.raises(EnvironmentError_):
            lc.inject(scenario, log)
        assert MARKER not in k.calls
        assert any(not entry["ok"] for entry in log.entries)
    else:
        lc.inject(scenario, log)
        assert k.calls[-1] == MARKER
        assert all(entry["ok"] for entry in log.entries)
    return k.calls, log.entries


@pytest.mark.parametrize("bank", [3, 4])
def test_every_failed_preparation_call_blocks_injection(bank):
    calls, _ = _exercise(bank)
    assert any(c[2:5] == ["patch", "deployment", "redis-cart"] for c in calls)
    assert {c[3] for c in calls if c[2:3] == ["annotate"]} == {"deployments", "services"}
    assert sum("--type=merge" in c for c in calls) == len(BOUTIQUE_DEPLOYMENTS) + 2
    assert any(c[2:5] == ["delete", "pods", "--all"] for c in calls)
    targets = BOUTIQUE_DEPLOYMENTS + (AMBIENT_DEPLOYMENTS if bank == 4 else ())
    assert {c[4] for c in calls if c[2:4] == ["rollout", "status"]} == {f"deployment/{n}" for n in targets}
    assert any(c[2:5] == ["delete", "events", "--all"] for c in calls)
    assert [c[4:] for c in calls if c[2:4] == ["delete", "replicaset"]] == [["old"]]
    home = next(i for i, c in enumerate(calls, 1) if "--raw" in c)
    for ordinal, command in enumerate(calls[:-1], 1):
        attempted, entries = _exercise(bank, fail_at=ordinal, blocked=True)
        assert attempted[ordinal - 1] == command
        if ordinal < home:
            assert not any(e["phase"] == "clean_slate" and e["ok"] for e in entries), command


def test_v4_requires_all_background_deployments_after_apply():
    calls, _ = _exercise(4)
    assert ["apply", "-f", str(AMBIENT_MANIFEST)] in calls
    for missing in AMBIENT_DEPLOYMENTS:
        ambient = tuple(n for n in AMBIENT_DEPLOYMENTS if n != missing)
        _exercise(4, ambient=ambient, blocked=True)


@pytest.mark.parametrize("remaining", [(), AMBIENT_DEPLOYMENTS[-1:], AMBIENT_DEPLOYMENTS])
def test_older_bank_cleans_even_a_partial_background(remaining):
    calls, _ = _exercise(3, ambient=remaining)
    removals = [c for c in calls if c[:3] == ["delete", "-f", str(AMBIENT_MANIFEST)]]
    assert len(removals) == int(bool(remaining))
    if remaining:
        assert "--ignore-not-found" in removals[0]


@pytest.mark.parametrize("resource", ["deployments", "replicasets"])
@pytest.mark.parametrize(
    "body",
    ["{", "[]", "null", "{}", '{"items":null}', '{"items":{}}', '{"items":[null]}', '{"items":[{}]}'],
)
def test_broken_resource_list_cannot_mean_an_empty_namespace(resource, body):
    calls, _ = _exercise(3, corrupt=(resource, body), blocked=True)
    assert not any(c[2:4] == ["delete", "replicaset"] for c in calls)


@pytest.mark.parametrize("spec", [None, {}, *({"replicas": v} for v in (None, False, True, "0", 0.0, -1))])
def test_validate_entire_replica_list_before_deleting_anything(spec):
    suspect = {"metadata": {"name": "unknown"}}
    if spec is not None:
        suspect["spec"] = spec
    body = json.dumps({"items": [OLD, suspect, LIVE]})
    calls, _ = _exercise(4, corrupt=("replicasets", body), blocked=True)
    assert not any(c[2:4] == ["delete", "replicaset"] for c in calls)


@pytest.mark.parametrize(
    "payload",
    [
        '{"items":[],"items":[]}',
        '{"items":[{"metadata":{"name":"old"},"spec":{"replicas":1,"replicas":0}}]}',
        json.dumps({"items": [OLD, OLD]}),
        json.dumps({"items": [{**OLD, "kind": "Deployment"}]}),
        json.dumps({"items": [{**OLD, "metadata": {"name": "old", "namespace": "other"}}]}),
        *(json.dumps({"items": [{**OLD, "metadata": {"name": n}}]}) for n in ["--all", "", "old/rs", None]),
    ],
)
def test_wrong_or_ambiguous_inventory_cannot_authorize_pruning(payload):
    calls, _ = _exercise(4, corrupt=("replicasets", payload), blocked=True)
    assert not any(c[2:4] == ["delete", "replicaset"] for c in calls)


@pytest.mark.parametrize("broken", ["empty", "bad annotations", "duplicate", "missing core"])
def test_invalid_core_inventory_stops_before_pod_removal(broken):
    items = [_deployment(n) for n in BOUTIQUE_DEPLOYMENTS]
    if broken == "empty":
        items.clear()
    elif broken == "bad annotations":
        items[0]["spec"]["template"]["metadata"]["annotations"] = "broken"
    elif broken == "duplicate":
        items.append(items[0])
    else:
        items.pop()
    calls, _ = _exercise(3, corrupt=("deployments", json.dumps({"items": items})), blocked=True)
    assert not any(c[2:4] == ["delete", "pods"] for c in calls)
