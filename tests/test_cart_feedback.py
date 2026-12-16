"""Serializer contract and byte accounting. No Holmes imports or saved logs."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import POD, PRIVATE, _page, _pair, _raw
from test_trajectory_cost import fixture, result

from scripts import cart_feedback_repro as experiment
from triage import cart_feedback as feedback
from triage import tool_evidence


class Call:
    def __init__(self, data):
        self.data = data
        self.body = data["result"]["data"]

    @classmethod
    def model_validate(cls, saved):
        return cls(deepcopy(saved))

    def to_client_dict(self):
        return self.data

    def to_llm_message(self, extra_metadata=None, supports_vision=True):
        meta = {key: self.data[key] for key in ("tool_name", "tool_call_id")}
        params = json.dumps(self.data["result"]["params"])
        head = tool_evidence._ECHO + params + tool_evidence._END + tool_evidence._META
        return {
            "role": "tool",
            "tool_call_id": meta["tool_call_id"],
            "name": meta["tool_name"],
            "content": head + json.dumps({**meta, **(extra_metadata or {})}) + self.body,
        }


def _case():
    raw = _raw(_page(*_pair()), _page(_pair()[1]))
    usage = fixture([result()], [result()])
    raw.update({k: v for k, v in usage.items() if k not in ("messages", "tool_calls")})
    for m in raw["messages"]:
        m["token_count"] = 10 if m["role"] == "tool" else 4
    for call in raw["tool_calls"]:
        call["result"]["data"] = "\n" + call["result"]["data"]
    return raw


def test_client_and_body_identical_except_for_the_extra_model_header():
    raw = _case()
    call = Call(raw["tool_calls"][0])
    request = raw["messages"][0]["tool_calls"][0]
    original = call.to_llm_message()
    before = deepcopy(raw)
    kind, tagged = feedback.trial(request, call)
    assert kind == "quote"
    assert raw == before and call.to_llm_message() == original
    assert tool_evidence.metadata_field(tagged["content"], feedback.KEY)
    assert tagged["content"].endswith(call.body)
    params = call.data["result"]["params"]
    assert feedback.suggest(params, tagged) is None
    # Strict production readers should not start trusting arbitrary extra metadata.
    assert tool_evidence.unpack(tagged["content"], params, request["id"], feedback.TOOL) == ("header", None)


@pytest.mark.parametrize(
    "damage",
    ["request_id", "client_id", "tool", "body", "params", "visible", "images", "error", "return", "status"],
)
def test_missing_or_conflicting_material_cannot_supply_a_suggestion(damage):
    raw = _case()
    call = Call(raw["tool_calls"][0])
    request = raw["messages"][0]["tool_calls"][0]
    saved = call.data["result"]
    if damage == "request_id":
        request["id"] = "other"
    elif damage == "client_id":
        call.data["tool_call_id"] = "other"
    elif damage == "tool":
        request["function"]["name"] = "other"
    elif damage == "body":
        saved["data"] += " "
    elif damage == "params":
        saved["params"]["limit"] = 99
    elif damage == "visible":
        call.body = "clipped"
    elif damage == "images":
        saved["images"] = [PRIVATE]
    elif damage == "error":
        saved["error"] = PRIVATE
    elif damage == "return":
        saved["return_code"] = False
    else:
        saved["status"] = "error"
    assert not feedback.trial(request, call)


@pytest.mark.parametrize(
    "change", ["extra", "same_key", "mutate", "strip", "echo", "code", "replace", "client", "ignore", "error"]
)
def test_changing_the_serializer_cannot_silently_modify_the_result(change):
    raw = _case()
    call = Call(raw["tool_calls"][0])
    render = call.to_llm_message

    def altered(extra_metadata=None):
        m = render(extra_metadata)
        if not extra_metadata:
            return m
        if change == "extra":
            return render({**extra_metadata, "other": "extra"})
        if change == "same_key":
            m["content"] = m["content"].replace('{"tool_name":', '{"cart_rpc_hint":"previous","tool_name":')
        if change == "mutate":
            call.body += "extra"
        if change == "strip":
            m["content"] = m["content"].replace("Unimplemented", "").replace("Unavailable", "")
        if change == "echo":
            m["content"] = " " + m["content"]
        if change == "code":
            m["return_code"] = False
        if change == "replace":
            return render({feedback.KEY: PRIVATE})
        if change == "client":
            call.data["result"]["return_code"] = 1
        if change == "ignore":
            return render()
        if change == "error":
            raise ValueError(PRIVATE)
        return m

    call.to_llm_message = altered
    assert not feedback.trial(raw["messages"][0]["tool_calls"][0], call)


def test_history_exposure_uses_return_order_and_keeps_raw_data_local():
    raw = _case()
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    data = experiment.audit(raw, Call)
    assert raw == before and data["messages"] == 2
    assert [(r["kind"], r["visible_from"], r["appearances"]) for r in data["rows"]] == [
        ("unpaired", 3, 1),
        ("quote", 2, 2),
    ]
    a, b = data["rows"]
    assert b["call"] == 2 and a["call"] == 1
    summary = experiment._summary([dict(row, run="run1") for row in data["rows"]], 2)
    assert summary["carried_bytes"] == a["added_bytes"] + 2 * b["added_bytes"]
    assert summary["runs_with_hint"] == 1 and summary["unchanged"] == 0
    assert all(s not in json.dumps(data) for s in (PRIVATE, POD, "GetQuote", "http.req.id", feedback.KEY))


@pytest.mark.parametrize("change", ["marked", "existing", "altered", "status", "compaction"])
def test_experiment_rejects_uncertain_histories(change):
    raw = _case()
    if change == "marked":
        raw["cart_feedback_mode"] = "unknown"
    if change == "existing":
        raw["messages"][1]["content"] = raw["messages"][1]["content"].replace(
            "tool_call_metadata={", 'tool_call_metadata={"cart_rpc_hint":"x",'
        )
    if change == "altered":
        raw["messages"][1]["content"] += "different"
    if change == "status":
        raw["tool_calls"][0]["result"]["status"] = "error"
    if change == "compaction":
        raw["num_compactions"] = 1
    with pytest.raises(ValueError):
        experiment.audit(raw, Call)
