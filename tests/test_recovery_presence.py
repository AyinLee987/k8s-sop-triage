"""Unknown is not absent. Never infer resource cleanup from a failed probe."""

import json

import pytest

from triage import remediate
from triage.boutique import BOUTIQUE_DEPLOYMENTS
from triage.kube import FakeRunner, KubeResult, resource_present
from triage.lifecycle import BoutiqueLifecycle, EnvironmentError_, Lifecycle, StepLog

ABSENT = KubeResult(True, "")
PRESENT = KubeResult(True, "pod/net-injector\n")
INVALID = [
    KubeResult(False, "", "Forbidden", 1),
    KubeResult(False, "", "NotFound", 1),
    KubeResult(False, "", "kubectl not found on PATH", 127),
    KubeResult(False, "", "synthetic timeout", -1, timed_out=True),
    KubeResult(False, "pod/net-injector", "partial reply", 1),
    KubeResult(True, "pod/other"),
    KubeResult(True, "pod/net-injector\npod/other"),
]


@pytest.mark.parametrize(
    "kind,name,namespace", [("pod", "net-injector", "infra-tools"), ("namespace", "rec-feature", None)]
)
@pytest.mark.parametrize("value", [True, False, None])
def test_presence_has_three_distinct_states(kind, name, namespace, value):
    expected = (["-n", namespace] if namespace else []) + [
        "get",
        kind,
        name,
        "--ignore-not-found",
        "-o",
        "name",
    ]

    def read(args, timeout):
        assert args == expected and timeout == 20
        if value is None:
            return INVALID[0]
        return KubeResult(True, f"{kind}/{name}\n" if value else "")

    assert resource_present(read, kind, name, namespace=namespace) is value


def _shop(*replies):
    pending = iter(replies)

    def handle(args):
        if "net-injector" in args:
            return next(pending)
        if "deployments,pods" in args:
            items = [
                {"metadata": {"name": name}, "kind": "Deployment", "status": {"readyReplicas": 1}}
                for name in BOUTIQUE_DEPLOYMENTS
            ]
            return KubeResult(True, json.dumps({"items": items}))
        if "--raw" in args:
            return KubeResult(True, "Online Boutique")
        return KubeResult(True, '{"items":[]}')

    lc = BoutiqueLifecycle(FakeRunner(handle), "/synthetic")
    lc._baseline = dict
    return lc


@pytest.mark.parametrize("reply", INVALID)
def test_ambiguous_presence_blocks_both_health_and_recovery_without_changes(reply):
    lc = _shop(reply)
    with pytest.raises(EnvironmentError_, match="cannot confirm absence"):
        lc.verify_healthy(StepLog(), wait_s=0)
    assert not any("--raw" in cmd for cmd in lc.k.calls)
    lc = _shop(reply)
    with pytest.raises(EnvironmentError_, match="cannot inspect"):
        remediate.recover(lc)
    assert len(lc.k.calls) == 1 and "get" in lc.k.calls[0]


@pytest.mark.parametrize("reply", INVALID)
def test_unreadable_lab_namespace_is_a_health_problem(reply):
    def handle(args):
        if args[:3] == ["get", "namespace", "rec-feature"]:
            return reply
        return KubeResult(True, '{"items":[]}')

    lc = Lifecycle(FakeRunner(handle), "lab", "/synthetic")
    assert "cannot confirm absence of namespace rec-feature" in lc.health_problems()


@pytest.mark.parametrize("after", [PRESENT, *INVALID])
def test_successful_delete_requires_a_fresh_verified_read_and_never_a_second_delete(after):
    lc = _shop(PRESENT, ABSENT, after)
    with pytest.raises(EnvironmentError_, match="cannot confirm net-injector removal"):
        remediate.recover(lc)
    assert [c[2] for c in lc.k.calls] == ["get", "delete", "get"]


def test_failed_delete_never_reports_success():
    lc = _shop(PRESENT, INVALID[0])
    with pytest.raises(EnvironmentError_, match="cannot confirm net-injector removal"):
        remediate.recover(lc)
    assert [c[2] for c in lc.k.calls] == ["get", "delete"]


def test_clean_namespace_needs_no_deletion_and_home_probe_remains_mandatory():
    lc = _shop(ABSENT, ABSENT)
    assert not remediate.recover(lc)
    lc.verify_healthy(StepLog(), wait_s=0)
    assert not any("delete" in cmd for cmd in lc.k.calls)
    assert any("--raw" in cmd for cmd in lc.k.calls)
