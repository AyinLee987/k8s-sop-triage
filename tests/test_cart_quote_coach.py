"""Live quote guidance uses only messages already returned to the caller."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange, sequence
from test_service_projection_guards import base

from triage import quote_coach as coach
from triage import tool_coach


def history(order="same_decision"):
    messages = sequence(order, peer="paymentservice")["messages"][:-1]
    messages[1]["content"] = messages[1]["content"].replace("Unavailable", "Unimplemented")
    return messages


def test_configuration_then_receiving_process_before_any_final_diagnosis():
    messages = history()
    before = deepcopy(messages)
    first = coach.advise(messages[:2])
    assert first["decision"] == 2 and first["action"] == "configuration"
    assert first["selector"] == first["shared"] == []
    assert first["caller"] == [
        {"issued": 1, "turn": 1, "visible_from": 2, "error_line": 1, "completion_line": 2}
    ]
    second = coach.advise(messages)
    assert second["decision"] == 3 and second["action"] == "receiver"
    assert second["selector"] == [
        {"issued": 2, "turn": 2, "visible_from": 3, "app": "paymentservice", "ports": "not_projected"}
    ]
    assert second["shared"] == [
        {"issued": 3, "turn": 2, "visible_from": 3, "peer": "paymentservice", "shared": 1}
    ]
    assert messages == before
    assert coach.advise(messages[:3] + list(reversed(messages[3:]))) == second
    for note in (first, second):
        output = json.dumps(note) + coach.describe(note)
        assert note["method_entry"] == note["receiver"] == "unknown"
        assert "仍未知" in output
        for s in (
            "private",
            "synthetic",
            "svc-query",
            "service-query",
            "slice-query",
            "fixture-member",
            "tool_call_id",
            "192.0.2.",
            "frontend-",
        ):
            assert s not in output
    assert [row[0]["issued"] for row in tool_coach._arrivals(messages)] == [2, 3]


@pytest.mark.parametrize("order", ["later", "prior", "while_pending"])
def test_latest_replies_are_not_backdated_or_assumed_to_be_the_cause_of_parallel_requests(order):
    messages = history(order)
    note = coach.advise(messages)
    assert note["action"] == "receiver" and len(note["shared"]) == len(note["selector"]) == 1
    before = coach.advise(messages[:4]) if order != "while_pending" else coach.advise(messages[:5])
    if order == "later":
        assert not before["selector"] and before["shared"] and before["action"] == "configuration"
    else:
        assert not before["shared"] and before["selector"]
    assert coach.advise(messages + [{"role": "assistant", "content": "private"}]) is None


def test_conflicting_configurations_need_versions_even_if_last_selector_matches():
    messages = history()
    args, data = base()
    data["results"][0]["selector"]["app"] = "shippingservice"
    req, reply, _ = _exchange(args, data, "third")
    note = coach.advise(messages + [req, reply])
    assert [row["app"] for row in note["selector"]] == ["paymentservice", "shippingservice"]
    assert note["action"] == "versions" and "生效时间" in coach.describe(note)
    assert note["receiver"] == note["method_entry"] == "unknown"


@pytest.mark.parametrize(
    "issue", ["status", "name", "data", "args", "unrelated", "duplicate", "nested", "wrong_cap"]
)
def test_no_hint_from_unsupported_or_conflicting_observations(issue):
    messages = history()
    a, b = messages[:2]
    if issue == "status":
        b["return_code"] = 1
    if issue == "name":
        b["name"] = "other"
    if issue == "data":
        b["data"] = "private"
    if issue == "args":
        a["tool_calls"][0]["arguments"] = "{}"
    if issue == "unrelated":
        b["content"] = b["content"].replace("Unimplemented", "Unavailable")
    if issue == "duplicate":
        messages.append(b)
    if issue == "nested":
        a["tool_calls"][0]["function"]["function_call"] = {}
    if issue == "wrong_cap":
        b["content"] = b["content"].replace("Showing all 2", "Showing all 4")
    assert coach.advise(messages) is None
    assert coach.describe(None) == ""


def test_selector_availability_does_not_depend_on_endpoint_reply_or_issue_order():
    messages = history()
    messages[3]["content"] = "private invalid"
    note = coach.advise(messages)
    assert not note["shared"] and note["action"] == "receiver"
    messages[4]["content"] = "private invalid"
    assert coach.advise(messages) is None
