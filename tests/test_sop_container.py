"""Moving the same variable to a helper changes attribution, never the client's credentials."""

from copy import deepcopy

import pytest
import sop_container_replay as lab
from fake_cluster import NS

from triage.agents import sop_steps
from triage.tools import summarize_workload


@pytest.mark.parametrize("app", ["api", "worker"])
@pytest.mark.parametrize("key", lab.VALUES)
@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("spec_first", [True, False])
@pytest.mark.parametrize("status_first", [True, False])
def test_client_identity_in_rules_and_model_evidence(app, key, direct, spec_first, status_first):
    assert lab.trial(app, key, direct, spec_first, status_first) == {
        "positive": direct,
        "held": not direct,
        "secret": False,
        "override": direct,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "other"),
        ("kind", "StatefulSet"),
        ("namespace", "elsewhere"),
        ("error", "timeout"),
        ("truncated", True),
        ("containers", []),
        ("containers", [{"name": "worker", "env": "a"}]),
    ],
)
def test_invalid_receipts_are_not_proof_of_absence(field, value):
    c, _ = lab.cluster("worker", "REDIS_HOST", True)
    row = summarize_workload(c.deploys["worker"])
    row[field] = value
    assert sop_steps.client_redis_overrides(row, client="worker", namespace=NS) is None


def test_duplicate_or_missing_target_is_unknown():
    c, _ = lab.cluster("worker", "REDIS_HOST", True)
    row = summarize_workload(c.deploys["worker"])
    target, helper = row["containers"]
    for items in ([helper], [target, target]):
        assert (
            sop_steps.client_redis_overrides({**row, "containers": items}, client="worker", namespace=NS)
            is None
        )
    old = deepcopy(row)
    assert sop_steps.client_redis_overrides(row, client="worker", namespace=NS) == [
        "REDIS_HOST=redis-primary"
    ]
    assert row == old
    target["env"].append("REDIS_HOST <- configMapKeyRef:conf/host")
    assert sop_steps.client_redis_overrides(row, client="worker", namespace=NS) is None
