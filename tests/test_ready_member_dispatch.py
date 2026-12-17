"""Opt-in return shape changes preserve selectors and non-address siblings."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_endpoint_dispatch import SECOND, _prefix
from test_endpoint_dispatch_repro import _api
from test_endpoint_query import ADDRESS, IP, query
from test_tool_preflight import _model

from scripts import ready_member_dispatch as trial
from triage import dispatch_response, first_address_draft

_API = "discovery.k8s.io/v1"


def _prepare(prefix, version=_API):
    pristine = deepcopy(prefix)
    result = first_address_draft.prepare_members(prefix, api_version=version)
    wrapped = dispatch_response.prepare_ready_members(prefix[:-1], _model(prefix[-1]), api_version=version)
    assert wrapped.summary() == result.summary()
    if wrapped.message is not None:
        assert wrapped.message.model_dump(**dispatch_response._WIRE) == result.message
    assert pristine == prefix
    return result


def _request(expr):
    return _prefix([query(expr)])[0]


@pytest.mark.parametrize("before", [IP, ADDRESS, IP.replace("ready", "Ready"), IP.replace("[]?", "[]")])
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("compact", [False, True])
def test_replace_only_the_address_member_preserving_predicate_and_metadata(before, wrapped, compact):
    expr = before.replace("|", '| select(.metadata.name == "{ready:foo.ip}") |', 1)
    expr = expr.replace(
        "{" + ("Ready" if "Ready:" in before else "ready") + ":", "{source:.metadata.name, Ready :"
    )
    expr = expr[:-1] + ", p:[.ports[]?|.port]}"
    if wrapped:
        expr = "[" + expr + "]"
    prefix = _request(expr)
    fn = prefix[-1]["tool_calls"][0]["function"]
    params = json.loads(fn["arguments"])
    if compact:
        params = {k: v for k, v in params.items() if v is not None}
        fn["arguments"] = json.dumps(params)
    before = deepcopy(prefix)
    proposal = _prepare(prefix)
    assert proposal.state == "ready" and proposal.positions == (1,)
    assert prefix == before
    fn2 = proposal.message["tool_calls"][0]["function"]
    args = json.loads(fn2["arguments"])
    assert args == {**params, "jq_expr": args["jq_expr"]}
    revised = args["jq_expr"]
    assert revised.startswith(expr[: expr.index("Ready :")]) and revised.endswith(expr[expr.index(", p:") :])
    assert ".conditions.ready" in revised and revised.count(".ip") == 1
    assert revised.count("[]?") == expr.count("[]?")
    assert _prepare([*prefix[:-1], proposal.message]).state == "unchanged"
    assert first_address_draft.prepare(prefix, api_version=_API).state == "unchanged"


@pytest.mark.parametrize(
    "expr",
    [
        SECOND,
        IP.replace("ready", "healthy"),
        IP.replace("{ready", "{members:.metadata.name,ready"),
        ADDRESS.replace("{ready", "{Members:.metadata.name,ready"),
        IP.replace("{ready", "{Ready:.metadata.name,ready"),
        IP.replace("{ready", "{ip:[.endpoints[]?.addresses[]?],ready"),
        IP.replace("}", ",ports:[.ports[]|.port]}"),
        IP.replace("|", '|select(.metadata.name=="other")|select(.metadata.name=="x")|'),
        IP.replace("|", '|select(.metadata.labels["app"]|test("x"))|'),
        ".items[]|{members:[.endpoints[]?|{ready:.addresses}]}",
        ".items[]|{ready:[.endpoints[]?|{addresses:.addresses,ready:.conditions.ready}]}",
        ".items[]|{ready:[.endpoints[]?.conditions.ready]}",
        IP + "|select(.ready)",
        " " * 4032 + IP,
    ],
)
def test_no_guessed_rebindings_alias_collision_or_second_projection(expr):
    assert _prepare(_request(expr)).message is None


@pytest.mark.parametrize("reason", ["other_api", "selector", "peer", "prior", "args", "paused", "other_kind"])
def test_no_automatic_dispatch_or_extra_alias_when_context_is_unclear(reason):
    prefix = _request(IP)
    version = _API
    if reason == "peer":
        prefix = _prefix([query(IP), query(ADDRESS)])[0]
    elif reason == "prior":
        prefix = _prefix([query(ADDRESS)], [query(IP)])[0]
    elif reason == "other_api":
        version = "v1"
    elif reason == "paused":
        prefix[-1]["pending_approval"] = True
    else:
        fn = prefix[-1]["tool_calls"][0]["function"]
        params = {
            "selector": {"label_selector": "app=x"},
            "args": {"extra": None},
            "other_kind": {"kind": "endpoints"},
        }[reason]
        fn["arguments"] = json.dumps(json.loads(fn["arguments"]) | params)
    assert _prepare(prefix, version).message is None


def _jq(expr, data):
    name = next(k for k, v in trial._TEMPLATES.items() if expr == v)
    if name == "error":
        return SimpleNamespace(
            returncode=5, stdout=b"", stderr=b'jq: error (at <stdin>:1): Cannot index string with string "ip"\n'
        )
    rows = []
    for item in json.loads(data)["items"]:
        if item["metadata"]["labels"]["cohort"] != "chosen":
            continue
        row = {"owner": item["metadata"]["name"], "ports": [p["port"] for p in item["ports"]]}
        if name == "members":
            row["members"] = [
                {"addresses": m["addresses"], "ready": m["conditions"].get("ready")} for m in item["endpoints"]
            ]
        else:
            row["ready"] = [address for m in item["endpoints"] for address in m["addresses"]]
        rows.append(row)
    return SimpleNamespace(
        returncode=0, stdout=b"".join(json.dumps(row).encode() + b"\n" for row in rows), stderr=b""
    )


def test_three_arms_verify_payload_size_and_membership_on_actual_messages(monkeypatch):
    monkeypatch.setattr(trial.pool, "_model", _model)
    result = trial.experiment(_api(), _jq)
    arms = result["arms"]
    assert arms["members"]["correct_partitions"] == arms["error"]["index_errors"] == 64
    assert arms["flat"]["addresses_unlinked"] == 384 and arms["members"]["addresses_ready"] == 96
    assert arms["members"]["message_bytes"] > arms["flat"]["message_bytes"] > 0
    assert not any(
        s in json.dumps(result) for s in ("192.0.2.", ".metadata", "2001:db8", "synthetic-", "jq_expr")
    )


@pytest.mark.parametrize("field,value", [("owner", "wrong"), ("members", []), ("ports", [1])])
def test_changed_scope_or_results_abort_the_whole_experiment(monkeypatch, field, value):
    monkeypatch.setattr(trial.pool, "_model", _model)

    def bad(expr, data):
        reply = _jq(expr, data)
        if expr == trial._TEMPLATES["members"]:
            rows = [json.loads(r) for r in reply.stdout.splitlines()]
            rows[1][field] = value
            reply.stdout = b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        return reply

    with pytest.raises(ValueError):
        trial.experiment(_api(), bad)
