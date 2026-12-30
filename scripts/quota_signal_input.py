"""R324. Read pinned observations in visibility order. Do not use a report or grade."""

import re
from datetime import datetime

from scripts import history_quota as base
from scripts import preflight_priority as priority
from scripts import priority_target as logs
from triage import boutique
from triage.redecision import require

h = base.h
DOC = logs.DOC.with_name("QUOTA_SIGNAL_INPUT.json")
DIGEST = "5e96387fd717e83930688539f187b876c521040e7aab74482aa730fcbd3e9be2"
RS = re.compile(r"([a-z0-9-]+)-[a-z0-9]{8,10}")
SERVICES = set(boutique.SERVICES)


def fields(item, query):
    """Only projections checked against the original jq arguments. Never infer containers[0]."""
    stamp = item.get("created")
    aliases = re.findall(
        r'\b(rev|gen|revision|revisions)\s*:\s*\.metadata\.annotations\["deployment\.kubernetes\.io/revision"\]',
        query,
    )
    metadata = item.get("annotations") or item.get("ann") or {}
    rev = metadata.get(base.REV) if isinstance(metadata, dict) else None
    for name in aliases:
        if item.get(name) is not None:
            require(rev is None or rev == item[name])
            rev = item[name]
    replicas = item.get("replicas", item.get("desired"))
    column = re.search(r"\b(?:replicas|desired)\s*:\s*\.(spec|status)\.replicas", query)
    containers = item.get("containers") or item.get("img") or item.get("res")
    for key in ("spec", "template"):
        nested = item.get(key) or {}
        if isinstance(nested, dict):
            containers = nested.get("spec", nested).get("containers", containers)
    cpu = None
    named = 0
    if type(containers) is list:
        for c in containers:
            if (
                not isinstance(c, dict)
                or c.get("name", c.get("c", c.get("n"))) != "server"
            ):
                continue
            named += 1
            res = c.get("resources") or c.get("res") or c.get("r") or {}
            lim = c.get("limits") or res.get("limits") or {}
            value = next(
                (c[k] for k in ("cpu", "cpu_lim", "cpu_l", "cpuLim") if k in c),
                lim.get("cpu"),
            )
            cpu = base.millis(value)
    require(
        named <= 1 and (replicas is None or type(replicas) is int and replicas >= 0)
    )
    require(replicas is None or column)
    return {
        "rev": int(rev) if rev else None,
        "created": int(datetime.fromisoformat(stamp).timestamp()) if stamp else None,
        "copies": replicas,
        "basis": column[1] if replicas is not None else None,
        "limit": cpu,
    }


def blinded(raw):
    history = logs.grades.follow.seal.messages(raw)
    require(history == raw["messages"])
    return {
        k: raw[k]
        for k in (
            "num_compactions",
            "num_llm_calls",
            "tool_calls",
            "prompt_version",
            "finish_reason",
        )
    } | {
        "messages": [
            row if row["role"] == "tool" else {**row, "content": "withheld"}
            for row in history
        ],
        "result": "withheld",
    }


def collect(raw):
    raw = blinded(raw)
    rs, metrics, turns = base.calls(raw)
    history = logs.grades.follow.seal.messages(raw)
    calls = logs.grades.follow.tool_coach._arrivals(history, latest_only=False)
    arguments = {p["issued"]: req for p, req, _ in calls}
    queries = []
    for p, req, _ in calls:
        name = logs.target(req)
        if name in SERVICES:
            queries.append([p["turn"], name])
    names = {}

    def alias(name):
        return names.setdefault(name, len(names) + 1)

    records = []

    def rows(items):
        for row in items:
            if type(row) is list:
                yield from row
            else:
                yield row

    unknown = 0
    for pos, items in rs:
        expr = base.tr._arguments(arguments[pos[0]])["jq_expr"]
        for item in rows(items):
            name = (item.get("name") or item.get("rs")) if type(item) is dict else None
            match = RS.fullmatch(name or "")
            if not match or match[1] not in SERVICES:
                unknown += 1
                continue
            records.append([pos, match[1], alias(name), fields(item, expr)])
    readings = []
    for service, row in sorted(metrics.items()):
        require(service in SERVICES)
        for pos, pod, hit, total, span in row:
            parent = pod.rsplit("-", 1)[0]
            valid = re.fullmatch(
                re.escape(service) + r"-[a-z0-9]{8,10}-[a-z0-9]{5}", pod
            )
            readings.append(
                [pos, service, alias(parent) if valid else None, hit, total, span]
            )
    reference = min(
        (r[3]["created"] for r in records if r[3]["created"] is not None), default=0
    )
    for r in records:
        if r[3]["created"] is not None:
            r[3]["created"] -= reference
    return {
        "turns": turns,
        "readings": readings,
        "rs": records,
        "unknown": unknown,
        "queries": queries,
    }


def recover():
    cases = {}
    for _, items in priority.inputs():
        for name, raw in items:
            require(name not in cases)
            cases[name] = collect(raw)
    require(len(cases) == 42)
    return cases


def verified():
    data = h.get(DOC)
    require(h.digest(data) == DIGEST and len(data) == 42)
    return data
