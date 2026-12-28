"""Measure prior status evidence and page capacity on the locked tool archives only."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from itertools import chain
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_handoff_replay as archive

from triage import (
    previous_owner,
    query_review,
    restart_coverage,
    tool_coach,
    tool_evidence,
    turn_replay,
)
from triage.redecision import require

_QUERIES = {"kubernetes_jq_query": "jq", "kubernetes_tabular_query": "table"}
# Search visible bodies only, excluding the instructions, to-dos and argument echoes.
_WIDE = {
    "last": r"last[\s_.-]*(?:state|termination)|previous[\s_.-]*(?:terminated|container)|上次退出|上次终止",
    "count": r"restart|重启",
    "positive": r"restart(?:Count|s)?\W{1,14}[1-9]\d{0,5}(?:\D|$)",
    "uid": r"(?:^|\b|[_.])uid\b",
    "exit": r"\bterminated\b|终止|exitCode|finishedAt",
    "backoff": r"OOMKilled|back[- ]?off|crashloop|RunContainerError|createcontainererror|Starterror",
}


def capacity(page, limit):
    """Placement of one additional strict oldest match before any token clipping."""
    if "losses" not in page:
        require(page["state"] in ("error", "unverified"))
        return page["state"]
    if limit is None or (type(limit) is int and limit == 0):
        return "no_positive_cap"
    require(type(limit) is int and limit > 0)
    require(page["shown"] == min(page["available"], limit))
    if page["shown"] < limit:
        return "open" if page["shown"] else "empty"
    return "omitting" if page["available"] > limit else "exact"


def objects(value):
    if type(value) is dict:
        yield value
        value = list(value.values())
    if type(value) is list:
        for part in value:
            yield from objects(part)


def jq_flags(row, expr, stats):
    """These are the aliases in this archive. A projected field is never a full identity."""
    flags = set()
    for obj in objects(row):
        if "lastState" in obj:
            v = obj["lastState"]
            states = v if type(v) is list else [v]
            require(states and all(type(s) is dict for s in states))
            flags.add("last_field")
            if any(states):
                flags.add("last_value")
        for key in ("restartCount", "restarts"):
            if key not in obj:
                continue
            x = obj[key]
            counts = x if type(x) is list else [x]
            if counts and type(counts[0]) is dict:
                require(re.search(r"\br:\s*\.restartCount\b", expr))
                counts = [item["r"] for item in counts]
            require(all(type(n) is int and n >= 0 for n in counts))
            init = (
                ".status.initContainerStatuses" in expr
                and ".status.containerStatuses" not in expr
            )
            stats["init_counts" if init else "jq_counts"] += len(counts)
            if any(counts):
                flags.add("init_positive" if init else "positive")
    return flags


def table_flags(params, data, stats):
    table = restart_coverage.projection(params, data)
    columns = [c.partition(":")[2] for c in params["columns"].split(",")]
    last = [i for i, c in enumerate(columns) if ".lastState" in c]
    if not last and not table:
        return
    stats["last_tables"] += bool(last)
    for row in data["rows"]:
        fields = row.split()
        require(len(fields) == len(columns))
        name = fields[columns.index(".metadata.name")]
        flags = set()
        if table:
            counts = table["rows"][name]
            stats["table_counts"] += len(counts)
            if any(counts):
                flags.add("positive")
        if last:
            stats["last_table_rows"] += 1
            flags.add("last_field")
            if any(
                v not in ("<none>", "map[]") for i in last for v in fields[i].split(",")
            ):
                flags.add("last_value")
        yield name, flags


def observations(messages, calls, stats, wide):
    seen = defaultdict(dict)
    by_id = {c["tool_call_id"]: c for c in calls}
    require(len(calls) == len(by_id))
    for pos, req, msg in tool_coach._arrivals(messages, latest_only=False):
        tool = req["function"]["name"]
        if tool == "fetch_pod_logs":
            continue
        stats["non_log"] += 1
        call = by_id[req["id"]]
        result = call["result"]
        require(call["tool_name"] == tool)
        params = result.get("params")
        status, body = turn_replay.visible_body(params, msg, tool)
        raw = result.get("data")
        if (
            status != "verified"
            or type(raw) is not str
            or body != raw.replace("\r\n", "\n")
        ):
            stats["unverified_body"] += 1
            continue
        stats[tool] += 1
        if tool in ("fetch_skill", "TodoWrite"):
            continue
        stats["screened"] += 1
        for label, pattern in _WIDE.items():
            wide[label] += bool(re.search(pattern, body, re.IGNORECASE))
        if tool == "boutique_pod_metrics":
            continue
        data = json.loads(body)
        stats["selectable"] += sum(
            previous_owner.select_owner(o) is not None for o in objects(data)
        )
        if tool not in _QUERIES or params.get("kind") != "pods":
            continue
        kind = _QUERIES[tool]
        stats[kind + "_pod"] += 1
        sent = json.loads(req["function"]["arguments"])
        args = {**dict.fromkeys(query_review._FIELDS[kind]), **sent}
        if query_review._classify(kind, args, data) != "nonempty":
            stats[kind + "_no_usable_rows"] += 1
            continue
        require(
            not tool_evidence.problem(
                call, sent, msg, body.strip(), compare_archive=True
            )
        )
        ns = args["namespace"]
        if kind == "table":
            rows = table_flags(args, data, stats)
        else:
            expr = args["jq_expr"]
            rows = []
            for row in data["results"]:
                flags = jq_flags(row, expr, stats)
                if "last_field" in flags:
                    stats["last_jq_rows"] += 1
                if flags:
                    name = (
                        row.get("name")
                        if re.search(r"\bname:\s*\.metadata\.name\b", expr)
                        else None
                    )
                    rows.append((name, flags))
        for name, flags in rows:
            stats.update(flags)
            if not name or not ns:
                stats["unbound_last"] += "last_field" in flags
                continue
            known = seen[ns, name]
            for flag in flags:
                when = pos["visible_from"]
                known[flag] = min(known.get(flag, when), when)
    return seen


def prior(seen, params, turn):
    key = params["namespace"], params["pod_name"]
    return {"prior_" + k for k, v in seen.get(key, {}).items() if v <= turn}


def run():
    a = archive.audit
    records = chain(
        (a.pilots._tools(r) for _, r in a.pilots._verified()), a.archive._records()
    )
    stats = Counter(positive=0, init_positive=0, last_value=0)
    wide, pages = Counter(), Counter(no_positive_cap=0)
    groups = defaultdict(Counter)
    for messages, calls in records:
        stats["traces"] += 1
        seen = observations(messages, calls, stats, wide)
        prior_flags = set()
        for page in archive._trace(messages, calls):
            params = calls[page["call"] - 1]["result"].get("params") or {}
            label = capacity(page, params.get("limit"))
            pages[label] += 1
            if "losses" not in page:
                continue
            service = "loadgen" if page["service"] == "loadgenerator" else "business"
            group = groups[
                service + ("_marked" if page["multiple_containers"] else "_unmarked")
            ]
            group[label] += 1
            flags = prior(seen, params, page["turn"])
            group.update(flags)
            prior_flags.update(flags)
        stats["traces_with_prior_last_field"] += "prior_last_field" in prior_flags
    require(stats["traces"] == 63 and pages.total() == 1387)
    require(pages.total() - pages["error"] - pages["unverified"] == 1318)
    return {"tools": stats, "body_hits": wide, "pages": pages, "by_source": groups}


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
