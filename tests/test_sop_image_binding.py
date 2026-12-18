"""Verify the actual waiting container by name before attributing a rollout image."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_image_binding_replay import APPS, GAPS, MARKER, MODES, REASONS, setup

from triage import pod_images
from triage.agents import RuleBaselineAgent, sop_steps


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("reason", REASONS)
@pytest.mark.parametrize("mode", MODES)
def test_name_and_image_belong_to_the_failing_container(app, reason, mode):
    tools, name = setup(app, mode, reason)
    d = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert d.status == "root_cause_found" and d.cause_category == "image_unavailable"
    assert d.object == {
        "kind": "Pod" if mode == "old" else "Deployment",
        "name": name if mode == "old" else app,
        "namespace": NS,
    }
    assert f"waiting={reason}" in d.evidence
    assert f"Pod/{name} container={'proxy' if mode.startswith('proxy') else app}" in d.evidence
    if mode == "old":
        assert "image=old-release:v8" in d.evidence
        assert "template_image=tiktok-k8s-lab:v1" in d.evidence
    elif mode.startswith("proxy"):
        assert "image=mesh-proxy:v2" in d.evidence and "tiktok-k8s-lab:v1" not in repr(d)
    else:
        assert "image=tiktok-k8s-lab:v1" in d.evidence
    assert tools.budget.tool_calls == len(tools.runner.calls) == 3


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("mode", GAPS)
def test_template_alone_does_not_identify_the_failing_image(app, mode):
    tools, _ = setup(app, mode)
    d = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert d.status == "undetermined" and not d.object and d.unknowns
    assert MARKER not in repr((d, tools._cache, tools.trace.events))
    assert "image=None" not in repr(d)


@pytest.mark.parametrize(
    "value",
    [
        "app:v1",
        "redis:7.0.2",
        "registry.example.org:5000/team/proxy:V2-rc.1",
        "proxy@sha256:" + "a" * 64,
    ],
)
def test_narrow_public_reference_forms(value):
    assert pod_images.reference(value)


@pytest.mark.parametrize(
    "value",
    [
        "app/image:tag?key=p",
        "user:password@registry/image",
        "https://registry/image",
        "a b",
        "a\n",
        "image@sha256:short",
        "a" * 256,
        {},
        2,
        True,
        None,
    ],
)
def test_never_publish_malformed_waiting_image(value):
    assert not pod_images.reference(value)


@pytest.mark.parametrize("key", ["owner", "name", "waiting_image", "replica"])
def test_altered_pod_snapshot_is_not_authoritative(key):
    tools, _ = setup("worker", "old")
    ab = sop_steps.find_abnormal(tools.overview())[0]
    data = sop_steps.collect_branch_evidence(tools, ab)
    edited = deepcopy(data)
    if key == "replica":
        edited["workload"]["truncated"] = True
    elif key == "waiting_image":
        edited["pod"]["containers"][0]["waiting_image"] = "elsewhere:v2"
    else:
        edited["pod"][key] = "other"
    assert pod_images.diagnosis(ab, edited, NS).status == "undetermined"
    assert pod_images.diagnosis(ab, data, NS).cause_category == "image_unavailable"
