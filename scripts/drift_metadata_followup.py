"""Offline evidence for a later tool change. Never evaluate an archived expression."""

from __future__ import annotations

import json
import re
from collections import Counter

from scripts import drift_followup, redecision
from triage import (
    decision_columns,
    decision_metadata,
    endpoint_query,
    endpoint_scope,
    query_preflight,
    query_review,
    tool_coach,
    turn_replay,
)
from triage.redecision import require

_TARGETS = {
    "replicasets": ("apps/v1", "annotations", "deployment.kubernetes.io/revision"),
    "endpointslices": ("discovery.k8s.io/v1", "labels", "kubernetes.io/service-name"),
}


def _projection(expr, kind):
    """Bind complete output fields in a final object. String occurrences alone never count."""
    _, field, key = _TARGETS[kind]
    if not isinstance(expr, str) or len(expr) > 4096 or "@" in expr or "~" in expr:
        return None

    def mark(m):
        return "~" if json.loads(m[0]) == key else "@"

    try:
        text = endpoint_query._LITERAL.sub(mark, expr)
        if not re.fullmatch(r"[a-zA-Z0-9_@~.,:{}()|\[\]?!=/ \t\r\n]+", text) or re.search(
            r"[\w.]\s+\w", text
        ):
            return None
        text = re.sub(r"\s+", "", text)
        if not text.startswith(".items[]|"):
            return None
        tail = text.removeprefix(".items[]|")
        selected = tail.startswith("select(")
        if selected:
            condition, sep, tail = tail.partition(")|")
            if not sep or not re.fullmatch(
                r"select\((?:\.metadata\.name\|test\(@\)|\.metadata\.name==@(?:or\.metadata\.name==@)*)",
                condition,
            ):
                return None
        fields = endpoint_query._fields(tail)
    except (ValueError, RecursionError):
        return None
    base = ".metadata." + field
    aliases = [name for name, path in fields.items() if path in (base, base + "[~]")]
    names = [name for name, path in fields.items() if path == ".metadata.name"]
    if len(aliases) != 1 or len(names) > 1:
        return None
    value = aliases[0]
    return value, fields[value] == base, names[0] if names else None, selected, fields


def _selection(expr, names):
    """After _projection has checked the grammar, compare names without running jq or a supplied regex."""
    head = endpoint_query._compact(expr).partition("{")[0]
    literals = [json.loads(m[0]) for m in endpoint_query._LITERAL.finditer(expr)]
    terms = literals[: head.count("@")]
    if head == ".items[]|select(.metadata.name|test(@))|":
        branches = endpoint_scope._branches(terms[0])
        require(all(endpoint_scope._matches(branches, name) for name in names))
        return "pattern", None
    require(terms and head == ".items[]|select(" + "or".join([".metadata.name==@"] * len(terms)) + ")|")
    targets = {endpoint_scope._name(term) for term in terms}
    require(names <= targets)
    return "names", targets


def _values(read):
    """Count visible strings, not the correctness of a service association or the provenance of an object."""
    kind = read.args["kind"]
    version, _, key = _TARGETS[kind]
    if read.state != "nonempty" or not (shape := _projection(read.args["jq_expr"], kind)):
        return None
    alias, whole, name, selected, fields = shape
    state, body = turn_replay.visible_body(read.args, read.reply, read.name)
    data = query_review._object(body) if state == "verified" else None
    # The request must match its own echo before considering a null selector in scope.
    params = query_review.service_scope_params(read.args, data)
    if query_review._classify("jq", params, data) != "nonempty" or data["scope"]["api_version"] != version:
        return None
    rows = data["results"]
    if not selected and len(rows) != data["total_items_processed"]:
        return None
    if not all(type(row) is dict and row.keys() == fields.keys() for row in rows):
        return None
    # Scope in the envelope cannot override an explicit contradictory row.
    # Check every direct projection, including aliases and anonymous results.
    namespaces = [key for key, path in fields.items() if path == ".metadata.namespace"]
    if namespaces:
        namespace = params["namespace"]
        if not isinstance(namespace, str) or not endpoint_scope._NAME.fullmatch(namespace):
            return None
        if any(row[key] != namespace for row in rows for key in namespaces):
            return None
    if name:
        try:
            names = {endpoint_scope._name(row[name]) for row in rows}
            if len(names) != len(rows):
                return None
            if params.get("namespace") and params.get("field_selector"):
                required, excluded = endpoint_scope._fields(params, data["total_items_processed"])
                if names & excluded or (required and names != required):
                    return None
            if selected:
                _selection(read.args["jq_expr"], names)
        except (ValueError, RecursionError):
            return None
    values = []
    for row in rows:
        val = row[alias]
        if whole:
            if val is not None and (
                not isinstance(val, dict) or not all(type(v) is str for v in val.values())
            ):
                return None
            val = (val or {}).get(key)
        if val is not None and not isinstance(val, str):
            return None
        values.append(val)
    return {
        "mode": "map" if whole else "key",
        "named": name is not None,
        "selected": selected,
        "rows": len(values),
        "nonblank": sum(bool(v and v.strip()) for v in values),
    }


def _issue(pos, req):
    args = decision_columns.table_args(req)
    if not args or (kind := args["kind"]) not in _TARGETS:
        return None
    if query_preflight.risk(req, pos["issued"], pos["turn"]) == "service_label":
        return "quoted_key"
    if not list(decision_metadata.checks(pos["turn"], [(pos["issued"], req)])):
        return None
    _, field, key = _TARGETS[kind]
    if any(part.partition(":")[2] == ".metadata." + field + "." + key for part in args["columns"].split(",")):
        return "metadata_path"
    return None


def audit(history, archive):
    arrivals = list(tool_coach._arrivals(history, latest_only=False))
    entries = []
    for pos, req, reply in arrivals:
        if kind := _issue(pos, req):
            source = drift_followup._read(pos, req, reply)
            require(source and source.state in ("nonempty", "empty", "diagnostic"))
            entries.append((kind, source))
    if not entries:
        # Even negative controls must have complete replies and an aligned archive.
        return drift_followup.bind(history, archive, {"rows": []})["rows"]
    reads = [
        r
        for pos, req, reply in arrivals
        if req["function"]["name"] == "kubernetes_jq_query"
        and (r := drift_followup._read(pos, req, reply))
        and not r.problem
    ]
    rows = []
    for kind, origin in entries:
        peers = []
        for read in reads:
            if any(origin.args.get(k) != read.args.get(k) for k in ("namespace", "kind")):
                continue
            phase = (
                "later"
                if read.pos["turn"] >= origin.pos["visible_from"]
                else "earlier"
                if read.pos["visible_from"] <= origin.pos["turn"]
                else "parallel"
            )
            peer = {
                **read.pos,
                "phase": phase,
                "state": read.state,
                "same_selectors": all(
                    origin.args.get(k) == read.args.get(k) for k in ("label_selector", "field_selector")
                ),
            }
            if phase == "later" and (values := _values(read)):
                peer["values"] = values
            peers.append(peer)
        rows.append(
            {
                **origin.pos,
                "kind": kind,
                "text_filter": bool(origin.args.get("filter_pattern")),
                "peers": sorted(peers, key=lambda p: p["issued"]),
            }
        )
    return drift_followup.bind(history, archive, {"rows": rows})["rows"]


def collect():
    records = {}
    counts = Counter()
    for label, history, archive in redecision.histories():
        counts["runs"] += 1
        if rows := audit(history, archive):
            records[label] = rows
        for row in rows:
            later = [p for p in row["peers"] if p["phase"] == "later"]
            same = [p for p in later if p["same_selectors"]]
            visible = [p["values"] for p in same if p.get("values", {}).get("nonblank")]
            named = [v for v in visible if v["named"]]
            counts.update(
                origins=1,
                later_calls=len(later),
                with_jq=int(bool(later)),
                with_rows=int(any(p["state"] == "nonempty" for p in later)),
                same_selectors=int(bool(same)),
                value_visible=int(bool(visible)),
                named=int(bool(named)),
                no_selection=int(bool(not row["text_filter"] and any(not v["selected"] for v in named))),
            )
    return {"counts": counts, "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify cross-tool metadata observations.") from None
