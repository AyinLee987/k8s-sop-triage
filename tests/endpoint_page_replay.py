"""Rebuild synthetic offline evidence and per-slice port proposals with page boundaries."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_endpoint_query import BAD_IP, query
from test_tool_localization_query import _raw

from triage import (
    endpoint_evidence,
    endpoint_groups,
    endpoint_query,
    endpoint_repair,
    endpoint_retry,
    tool_followup,
    trajectory,
)

_BASE = "[.items[]|{name:.metadata.name,ports:.ports,"
_DIRECT = _BASE + "a:[.endpoints[]?.addresses[]?]}]"
_MEMBER = _BASE + "e:[.endpoints[]?|{a:[.addresses[]?],r:.conditions.ready}]}]"
_REUSE = _BASE + "e:[.endpoints[]?|{a:.addresses,p:[.ports[]?|.port]}]}]"
_LAYOUTS = {"single": (3,), "first": (1, 2), "last": (2, 1), "three": (1, 1, 1)}


def _input(kind, layout, reverse):
    rows = []
    expr = {"direct": _DIRECT, "member": _MEMBER, "reuse": _REUSE}[kind]
    for i in range(3):
        ip = [f"192.0.2.{i + 1}"]
        row = {"name": f"slice-{i}", "ports": [{"name": "http", "port": 8000 + i, "protocol": "TCP"}]}
        if kind == "direct":
            row["a"] = ip
        elif kind == "member":
            row["e"] = [{"a": ip, "r": (True, False, None)[i]}]
        else:
            row["e"] = [{"a": ip, "p": []} for _ in range(i + 1)]
        rows.append(row)
    if reverse:
        rows.reverse()
    arrays = []
    for n in _LAYOUTS[layout]:
        arrays.append(rows[:n])
        rows = rows[n:]
    good = query(expr, arrays)
    result = good["result"]
    data = json.loads(result["data"])
    data["total_items_processed"] = 3
    result["data"] = json.dumps(data)
    if kind == "reuse":
        return _raw([good])
    bad = query(expr.replace(".addresses[]?]", ".addresses[]?.ip]"), err=BAD_IP)
    return _raw([bad], [good])


def _facts(raw):
    original = deepcopy(raw)
    trace = trajectory.review(raw)
    result = raw["tool_calls"][-1]["result"]
    view = endpoint_evidence.summarize(result["params"], result["data"], address_states=True)
    index = {r["tool_call_id"]: n for n, r in enumerate(raw["tool_calls"], 1)}
    obs = endpoint_retry.scan(raw["messages"], index)["observations"][-1]
    audit = tool_followup.audit(raw)
    groups = endpoint_groups.inspect(raw)
    proposals = list(endpoint_repair.proposals(raw, trace))
    findings = endpoint_query.assess(raw, trace)
    aligned = findings[0].get("later") if findings else None
    assert raw == original
    return view, obs, audit, groups, proposals, aligned


def run():
    counts = {k: Counter() for k in ("single", "multi")}
    for kind, layout, reverse in product(("direct", "member", "reuse"), _LAYOUTS, (True, False)):
        raw = _input(kind, layout, reverse)
        view, obs, audit, groups, plans, aligned = _facts(raw)
        stats = counts["single" if layout == "single" else "multi"]
        stats["cases"] += 1
        stats["counts"] += bool(view)
        stats["addresses"] += bool(obs.get("addresses"))
        if kind == "member" and view:
            assert [view["addresses_" + s] for s in ("ready", "not_ready", "unknown")] == [1, 1, 1]
            stats["readiness"] += 1
        if kind == "reuse":
            if plans:
                (plan,) = plans
                original = json.loads(raw["tool_calls"][0]["result"]["data"])["results"]
                expected = deepcopy(original)
                for page in expected:
                    for row in page:
                        for member in row["e"]:
                            member["p"] = [row["ports"][0]["port"]]
                assert plan.summary["action"] == "reuse" and plan.reconstructed == expected
                stats["reused"] += 1
                stats["members"] += plan.summary["endpoint_rows"]
            continue
        stats["followup"] += bool(audit["rows"][0]["followups"])
        stats["full"] += groups["groups"][0]["first_full"] == [2]
        if kind == "direct":
            stats["direct_match"] += bool(aligned)
    return counts


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
