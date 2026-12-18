"""Correct only an identifiable image mix-up on the same Pod, container and waiting event."""

import json
from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_image_binding_replay import GAPS, MARKER, setup
from sop_image_claim_replay import APPS, CHANGES, MODES, claim, trial

from triage import config_privacy
from triage.agents import CodeSopAgent
from triage.llm import ChatResult, FakeLLM
from triage.tools import summarize_container_spec


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("free", [False, True])
def test_require_an_exact_container_reference_and_known_image(app, mode, change, free):
    result, tools, expected, text = trial(app, mode, change, free)
    d = result.diagnosis
    assert all(item in text for item in expected["evidence"])
    assert tools.budget.tool_calls == len(tools.runner.calls) == 3 and tools.budget.model_calls == 1 + free
    assert ("free_investigation" in result.notes) == free
    assert "unverified narrative" not in repr(d)
    if change in ("correct", "known"):
        assert d.cause_category == "image_unavailable" and d.object == expected["object"]
        assert d.evidence[:3] == expected["evidence"]
        assert ("image_review:corrected" in result.notes) == (change == "known")
    else:
        assert d.status == "undetermined" and not d.object and d.unknowns


@pytest.mark.parametrize("mode", GAPS)
@pytest.mark.parametrize("app", APPS)
def test_even_a_confident_image_claim_cannot_replace_missing_configuration(mode, app):
    tools, pod = setup(app, mode)
    answer = claim(app, "proxy", pod, "correct")
    model = FakeLLM([ChatResult(json.dumps(answer))])
    result = CodeSopAgent(model).diagnose("check", NS, tools)
    assert result.diagnosis.status == "undetermined" and result.notes == ["image_review:unbound"]
    assert MARKER not in repr(model.seen)


@pytest.mark.parametrize(
    "change", ["original", "complete", "extra", "two_images", "additional_receipt", "other_cause"]
)
def test_revalidate_after_handoff_and_ignore_unrelated_categories(change):
    tools, pod = setup("worker", "old")
    answer = claim("worker", "old", pod, "correct")
    steps = [ChatResult('{"status":"undetermined"}')]
    if change == "complete":
        answer["evidence"].append("template_image=tiktok-k8s-lab:v1")
        answer["evidence"].reverse()
    elif change == "extra":
        answer["evidence"].append("unknown event")
    elif change == "two_images":
        answer["evidence"].append("image=tiktok-k8s-lab:v1")
    elif change == "additional_receipt":
        steps.append(ChatResult("", [{"name": "get_pod", "id": "more", "arguments": {"name": pod}}]))
    elif change == "other_cause":
        answer["cause_category"] = "other"
    steps.append(ChatResult("", [{"name": "submit_diagnosis", "id": "final", "arguments": answer}]))
    result = CodeSopAgent(FakeLLM(steps)).diagnose("check", NS, tools)
    if change in ("complete", "original"):
        assert result.diagnosis.status == "root_cause_found" and "image_review:verified" in result.notes
    elif change == "other_cause":
        assert result.notes == ["free_investigation"] and result.diagnosis.cause_category == "other"
    else:
        assert result.diagnosis.status == "undetermined"


def test_malformed_template_reference_is_hidden_before_judgment():
    raw = {"name": "api", "image": "https://user:" + MARKER + "@host/repo:v1"}
    saved = deepcopy(raw)
    assert summarize_container_spec(raw)["image"] == config_privacy.HIDDEN
    assert raw == saved
