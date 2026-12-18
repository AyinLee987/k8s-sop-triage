"""End-to-end disagreement checks for Service endpoint reads."""

import pytest
from sop_slice_readiness_replay import CONTROLS, DAMAGED, NS, handle_for, observe, page

from triage import endpoint_readiness
from triage.agents.sop_steps import _service_check
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("mode", DAMAGED)
def test_inconclusive_read_objects_cannot_make_or_clear_a_fault(mode):
    result = observe(mode)
    assert result["code"] == result["rule"] == "undetermined"
    # The harness queried only slices, without the Service UID or lifecycle metadata.
    expected = 1 if mode in {"bad_owner_uid", "deleted_service"} else None
    assert result["harness"] == expected
    assert result["code_reads"] == result["rule_reads"] == (12 if mode == "deleted_service" else 13)
    tools = ReadOnlyTools(FakeRunner(handle_for(mode)), NS, Budget())
    response = tools.get_service("api")
    assert "ready_endpoints" not in response
    issues, gaps = _service_check(response, "api")
    assert not issues and len(gaps) == 1
    assert all(x not in repr(response) for x in ("foreign", "old-service", "10.0.0.2"))
    if mode != "deleted_service":
        assert response["selector"] == {"app": "api"} and response["endpoints_error"]["error"] == "bad_output"
    tools.get_service("api")
    assert tools.budget.tool_calls == 1 and tools.budget.duplicate_calls == 1


@pytest.mark.parametrize("mode", CONTROLS)
def test_preserve_complete_counts_including_zero(mode):
    expected = {"one": 1, "mixed": 1, "legacy": 2}.get(mode, 0)
    assert observe(mode)["harness"] == expected
    tools = ReadOnlyTools(FakeRunner(handle_for(mode)), NS, Budget())
    response = tools.get_service("api")
    assert len(response["ready_endpoints"]) == expected and "endpoints_error" not in response


@pytest.mark.parametrize(
    "field,bad",
    [
        ("metadata", None),
        ("metadata", {"continue": False}),
        ("metadata", {"remainingItemCount": False}),
        ("metadata", {"namespace": "foreign"}),
        ("apiVersion", "wrong"),
        ("kind", "SomeList"),
        ("items", [{"endpoints": []}]),
    ],
)
def test_malformed_envelope_never_means_zero(field, bad):
    reply = page("empty")
    reply[field] = bad
    assert endpoint_readiness.ready_entries(reply, NS, "api") is None


@pytest.mark.parametrize(
    "field,bad",
    [
        ("labels", {}),
        ("labels", None),
        ("namespace", "foreign"),
        ("ownerReferences", [None]),
        ("ownerReferences", {}),
        ("ownerReferences", [{"kind": "Service", "name": "api", "apiVersion": "v2"}]),
    ],
)
def test_contradictory_metadata_is_also_rejected_on_empty_slice(field, bad):
    reply = page("empty")
    reply["items"][0]["metadata"][field] = bad
    assert endpoint_readiness.ready_entries(reply, NS, "api", service_uid="svc-a") is None


def test_ready_addresses_are_available_without_target_name():
    reply = page("one")
    ep = reply["items"][0]["endpoints"][0]
    del ep["targetRef"]
    assert endpoint_readiness.ready_entries(reply, NS, "api") == ["10.0.0.2"]
    reply.update(kind="EndpointSliceList", apiVersion=endpoint_readiness.API)
    assert endpoint_readiness.ready_entries(reply, NS, "api") == ["10.0.0.2"]


def test_checked_selector_is_retained_independently_of_unknown_endpoints():
    tools = ReadOnlyTools(FakeRunner(handle_for("null")), NS, Budget())
    response = tools.get_service("api")
    response["selector"] = {"app": "drift"}
    issues, gaps = _service_check(response, "api")
    assert len(issues) == 1 and "selector=" in issues[0] and len(gaps) == 1
