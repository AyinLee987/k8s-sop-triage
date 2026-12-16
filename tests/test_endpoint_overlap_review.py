"""Compare evidence arrival, without claiming a response caused a parallel request."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_guards import base
from test_service_projection_review import sample

from scripts import endpoint_overlap_review as review
from triage import tool_evidence as te


def _exchange(params, data, cid):
    meta = {"tool_name": "kubernetes_jq_query", "tool_call_id": cid}
    body = json.dumps(data)
    content = te._ECHO + json.dumps(params) + te._END + te._META + json.dumps(meta) + body
    request = {
        "role": "assistant",
        "tool_calls": [{"id": cid, "function": {"name": meta["tool_name"], "arguments": json.dumps(params)}}],
    }
    message = {"role": "tool", "name": meta["tool_name"], "tool_call_id": cid, "content": content}
    archive = {**meta, "result": {"status": "success", "data": body, "params": params}}
    return request, message, archive


def sequence(order="prior", peer=None):
    raw = sample()
    first, a, service, b, final = raw["messages"]
    if peer:
        from test_service_projection_guards import base as svc

        params, data = svc()
        data["results"].append({"name": "paymentservice", "selector": {"app": peer}})
        data.update(matches_found=2, total_items_processed=2)
        service, b, raw["tool_calls"][1] = _exchange(params, data, "service-query")
    query, c, call = _exchange(*base(), "slice-query")
    raw["tool_calls"].append(call)
    if order == "same_decision":
        service["tool_calls"].extend(query["tool_calls"])
        tail = [service, c, b]
    elif order == "later":
        tail = [query, c, service, b]
    elif order == "while_pending":
        tail = [query, service, b, {"role": "assistant", "content": "waiting"}, c]
    else:
        tail = [service, b, query, c]
    raw["messages"] = [first, a, *tail, final]
    return raw


@pytest.mark.parametrize("order", ["prior", "same_decision", "later", "while_pending"])
@pytest.mark.parametrize("reverse", [True, False])
def test_same_earlier_and_in_flight_are_distinct_and_later_is_withheld(order, reverse):
    raw = sequence(order)
    if reverse:
        raw["tool_calls"].reverse()
    before = deepcopy(raw)
    (obs,) = review.audit(raw)
    assert raw == before
    assert obs["state"] == "checked" and obs["call"] == (1 if reverse else 3)
    (pair,) = obs["pairs"]
    assert not pair["expected_same_app"]
    if order == "later":
        assert pair["selector_checks"] == []
    else:
        (check,) = pair["selector_checks"]
        assert check == {
            "timing": order,
            "call": 2,
            "visible_from": 4 if order == "while_pending" else 3,
            "service": "shippingservice",
            "selected_app": "paymentservice",
            "peer_selector": "not_observed",
        }
    text = json.dumps(obs)
    assert all(
        k not in text for k in ("192.0.2.", "fixture-member", "kubernetes.io", "slice-query", "targetRef")
    )


@pytest.mark.parametrize("app,expected", [("paymentservice", "same_app"), ("cartservice", "other_app")])
def test_compare_the_second_selector_only_if_projected_in_the_same_service_query(app, expected):
    (obs,) = review.audit(sequence(peer=app))
    (check,) = obs["pairs"][0]["selector_checks"]
    assert check["peer_selector"] == expected


@pytest.mark.parametrize("target", ["service", "slice"])
@pytest.mark.parametrize("defect", ["bare", "archive", "args", "return", "error"])
def test_nonverified_replies_cannot_join(target, defect):
    raw = sequence()
    index = 1 if target == "service" else 2
    result = raw["tool_calls"][index]["result"]
    msg = raw["messages"][index * 2 + 1]
    if defect == "bare":
        msg["content"] = te._META + msg["content"].split(te._META)[1]
    if defect == "archive":
        result["data"] = "{}"
    if defect == "args":
        result["params"]["namespace"] = "other"
    if defect == "return":
        msg["return_code"] = True
    if defect == "error":
        result["status"] = "error"
    obs = review.audit(raw)
    if target == "service":
        assert obs[0]["pairs"][0]["selector_checks"] == []
    else:
        assert all("pairs" not in r for r in obs)


def test_partial_pages_do_not_join_across_queries():
    params, data = base()
    raw = sample()
    for i, item in enumerate(data["results"]):
        req, msg, arch = _exchange(
            params, {**data, "results": [item], "matches_found": 1, "total_items_processed": 1}, f"private-{i}"
        )
        raw["messages"][-1:-1] = [req, msg]
        raw["tool_calls"].append(arch)
    a, b = review.audit(raw)
    assert a["pairs"] == b["pairs"] == []


def test_invalid_chronology_and_new_file_guards(tmp_path, monkeypatch, capsys):
    raw = sequence()
    with pytest.raises(ValueError, match="unverified chronology"):
        review.audit({**raw, "num_compactions": 1})
    out = tmp_path / "checks.json"
    data = {"summary": {"runs": 1}, "observations": review.audit(raw)}
    monkeypatch.setattr(review, "reproduce", lambda: data)
    assert review.main(["--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out) == data["summary"]
    with pytest.raises(SystemExit):
        review.main(["--out", str(out)])
    assert json.loads(out.read_bytes()) == data
