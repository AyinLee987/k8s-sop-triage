"""In-memory Holmes exchanges with no incident archive or model calls."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import example
from test_service_projection_guards import base

from scripts import service_projection_review as review
from triage import tool_evidence as te


def sample(name="shippingservice", app="paymentservice"):
    params, data = base()
    data["results"][0].update(name=name, selector={"app": app})
    raw = example()
    meta = {"tool_call_id": "private-query", "tool_name": "kubernetes_jq_query"}
    args, body = json.dumps(params), json.dumps(data)
    content = te._ECHO + args + te._END + te._META + json.dumps(meta) + body
    fn = {"arguments": args, "name": meta["tool_name"]}
    raw["messages"][-1:-1] = [
        {"role": "assistant", "tool_calls": [{"id": meta["tool_call_id"], "function": fn}]},
        {"role": "tool", "name": meta["tool_name"], "tool_call_id": meta["tool_call_id"], "content": content},
    ]
    raw["tool_calls"].append({**meta, "result": {"status": "success", "params": params, "data": body}})
    return raw


def checked(raw):
    before = deepcopy(raw)
    (obs,) = review.audit(raw)
    assert raw == before
    assert obs["state"] == "checked" and obs["rows"] == 1
    assert obs["ports"] == {"not_projected": 1}
    text = json.dumps(obs, allow_nan=False)
    for secret in ("private", "tool_call_id", "service, currencyservice", ".metadata", "spec.", "error:"):
        assert secret not in text
    return obs


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("broken_final", [False, True])
def test_prior_call_is_linked_by_visible_time_and_logical_service(reverse, broken_final):
    raw = sample()
    if reverse:
        raw["tool_calls"].reverse()
    if broken_final:
        raw["messages"][-1]["content"] = raw["result"] = "unparseable report"
    obs = checked(raw)
    assert (obs["call"], obs["turn"], obs["visible_from"]) == (1 if reverse else 2, 2, 3)
    assert obs["differences"] == [
        {
            "service": "shippingservice",
            "expected_app": "shippingservice",
            "selected_app": "paymentservice",
            "changed": True,
            "ports": "not_projected",
            "prior_cart_calls": [
                {
                    "call": 2 if reverse else 1,
                    "visible_from": 2,
                    "rpc": "shippingservice.GetQuote",
                    "code": "Unavailable",
                }
            ],
        }
    ]


@pytest.mark.parametrize("order", ["parallel", "reversed_parallel", "later", "unrelated", "failed_log"])
def test_a_caller_must_be_visible_before_the_specific_query(order):
    raw = sample("paymentservice", "shippingservice") if order == "unrelated" else sample()
    first, a, second, b, final = raw["messages"]
    if "parallel" in order:
        first["tool_calls"].extend(second["tool_calls"])
        raw["messages"] = [first, a, b, final] if order == "parallel" else [first, b, a, final]
    elif order == "later":
        raw["messages"] = [second, b, first, a, final]
    elif order == "failed_log":
        a["status"] = "error"
    (diff,) = checked(raw)["differences"]
    assert not diff["prior_cart_calls"]


def test_no_mismatch_on_the_logical_service_means_no_link():
    assert checked(sample(app="shippingservice"))["differences"] == []


@pytest.mark.parametrize("defect", ["tool", "echo", "args", "id", "failed", "bare", "archive", "conflict"])
def test_mismatched_history_or_saved_result_cannot_support_a_claim(defect):
    raw = sample()
    msg = raw["messages"][3]
    result = raw["tool_calls"][1]["result"]
    if defect == "tool":
        msg["name"] = "other_tool"
        with pytest.raises(ValueError, match="unverified chronology"):
            review.audit(raw)
        return
    elif defect == "echo":
        msg["content"] = msg["content"].replace("boutique", "other", 1)
    elif defect == "args":
        result["params"]["namespace"] = "elsewhere"
    elif defect == "id":
        msg["content"] = msg["content"].replace("private-query", "private-other")
    elif defect == "failed":
        msg["return_code"] = 1
    elif defect == "bare":
        msg["content"] = te._META + msg["content"].split(te._META)[1]
    elif defect == "archive":
        result["status"] = "error"
    else:
        result["data"] = result["data"].replace("paymentservice", "shippingservice")
    assert all(row["state"] == "unverified" and "differences" not in row for row in review.audit(raw))


@pytest.mark.parametrize("key", ["num_compactions", "num_llm_calls"])
def test_unverified_turn_map_invalidates_the_history(key):
    raw = sample()
    raw[key] = 12
    with pytest.raises(ValueError, match="unverified chronology"):
        review.audit(raw)


def test_writing_requires_new_path(tmp_path, monkeypatch, capsys):
    path = tmp_path / "example.json"
    sample_report = {"summary": {"runs": 1}, "observations": review.audit(sample())}
    monkeypatch.setattr(review, "reproduce", lambda: sample_report)
    assert review.main(["--out", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"runs": 1}
    before = path.read_bytes()
    assert json.loads(before) == sample_report
    with pytest.raises(SystemExit):
        review.main(["--out", str(path)])
    assert path.read_bytes() == before
