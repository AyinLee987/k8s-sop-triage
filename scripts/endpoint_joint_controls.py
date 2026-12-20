"""Replay two closed projection shapes on synthetic data. Never execute archived jq."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import endpoint_controls
from triage import endpoint_port_fields, endpoint_query, endpoint_repair
from triage.redecision import require

# Independent fixtures. No expression or arguments from an investigation enter the executor.
NUMBER = ".items[] | {name:.metadata.name,endpoints:[.endpoints[]? | {addresses:[.addresses[]?.ip],conditions:.conditions,ports:[.ports[]? | .port]}]}"
RECORD = '.items[] | {svc:.metadata.labels["kubernetes.io/service-name"],ep:[.endpoints[]? | {addrs:[.addresses[]?.ip],ready:.conditions.ready,port:.ports}]}'
TEMPLATES = (NUMBER, RECORD)
STATES = ("full", "no_members", "missing", "null", "empty")
SCOPE = {
    "api_version": "discovery.k8s.io/v1",
    "namespace": "boutique",
    "resource": "endpointslices",
    "label_selector": None,
    "field_selector": None,
}


def synthetic(state, reverse):
    require(state in STATES and type(reverse) is bool)
    items = []
    for i in range(2):
        meta = {"name": f"slice-{i}", "labels": {"kubernetes.io/service-name": "synthetic"}}
        members = [{"addresses": [f"192.0.2.{10 * i + n}"], "conditions": {"ready": n == 1}} for n in (1, 2)]
        row = {
            "metadata": meta,
            "addressType": "IPv4",
            "endpoints": members,
            "ports": [{"name": "http", "protocol": "TCP", "port": 8080 + i}],
        }
        items.append(row)
    last = items[-1]
    if state == "no_members":
        last["endpoints"] = []
    if state == "missing":
        del last["ports"]
    if state == "null":
        last["ports"] = None
    if state == "empty":
        last["ports"] = []
    if reverse:
        items.reverse()
    return {"items": items}


def params(expr):
    return {
        "jq_expr": expr,
        "kind": "endpointslices",
        "namespace": "boutique",
        "field_selector": None,
        "label_selector": None,
    }


def invoke(jq, expr, obj):
    response = jq(expr, json.dumps(obj, allow_nan=False).encode())
    if response.returncode:
        require(b'Cannot index string with string "ip"' in response.stderr)
        return None
    require(not response.stderr)
    rows = [json.loads(line) for line in response.stdout.splitlines()]
    require(len(rows) == len(obj["items"]))
    return rows


def bound(expr):
    require(expr in TEMPLATES)
    revised = endpoint_repair._rewrite(expr)
    require(revised is not None)
    return endpoint_repair.Proposal({"edits": ["drop_ip", "slice_ports"]}, params(revised))


def targets(expr):
    return endpoint_port_fields.targets(endpoint_query._projection(expr), {"addresses", "ports"})


def receipt(rows):
    return {"results": rows, "total_items_processed": len(rows), "scope": dict(SCOPE)}


def inspect(expr, plan, rows):
    observed = endpoint_port_fields.witness(
        targets(expr), plan.params, receipt(rows), {}, plan, expr, matching=False
    )
    return observed[0] if observed else []


def baseline(path):
    counts = Counter()
    with endpoint_controls._verified_jq(path) as jq:
        for expr in TEMPLATES:
            plan = bound(expr)
            shape = endpoint_query._projection(expr)
            addr = "addresses" if expr == NUMBER else "addrs"
            for state in STATES:
                for reverse in (False, True):
                    obj = synthetic(state, reverse)
                    require(invoke(jq, expr, obj) is None)
                    only = invoke(jq, expr.replace(".ip]", "]"), obj)
                    both = invoke(jq, plan.params["jq_expr"], obj)
                    for src, short, fixed in zip(obj["items"], only, both, strict=True):
                        for member, a, b in zip(
                            src["endpoints"],
                            short[shape.endpoint_key],
                            fixed[shape.endpoint_key],
                            strict=True,
                        ):
                            require(a[addr] == b[addr] == member["addresses"])
                            require(a[shape.port_key] == ([] if expr == NUMBER else None))
                            value = src.get("ports")
                            if value is not None and expr == NUMBER:
                                value = [v["port"] for v in value]
                            require(b[shape.port_key] == value)
                    fields = inspect(expr, plan, both)
                    if state == "no_members":
                        empty_row = next(r for r in both if r[shape.endpoint_key] == [])
                        require(shape.port_key not in empty_row)
                        require(
                            next(s for s in obj["items"] if not s["endpoints"])["ports"][0]["port"] == 8081
                        )
                    require("addresses" in fields)
                    require((fields == list(targets(expr))) == (state == "full"))
                    counts.update(
                        cases=1,
                        clean_jq_only=1,
                        clean_jq_both=1,
                        addresses=1,
                        all_fields=state == "full",
                        missing_member_projection=state == "no_members",
                    )
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--jq", type=Path, required=True)
    print(json.dumps(baseline(parser.parse_args().jq), sort_keys=True))
