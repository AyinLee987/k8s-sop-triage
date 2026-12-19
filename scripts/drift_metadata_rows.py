"""Compare *visible* ReplicaSet names and creation times, never historical object identity.

Only fixed projections in unmodified, archived Holmes replies qualify. Never run
a historical filter, jq program or regex. Do not print names, revisions or rows.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from datetime import datetime

from scripts import drift_followup, drift_metadata_followup, redecision
from triage import (
    decision_columns,
    endpoint_query,
    endpoint_scope,
    query_review,
    tool_coach,
    turn_replay,
)
from triage.redecision import require

_KIND = "replicasets"
_VERSION, _, _KEY = drift_metadata_followup._TARGETS[_KIND]
_NAME = ".metadata.name"
_CREATED = ".metadata.creationTimestamp"
_MAP = ".metadata.annotations"
_BROKEN = _MAP + "." + _KEY
_COUNTS = {".spec.replicas", ".status.readyReplicas"}
_IMAGES = {".spec.template.spec.containers[" + index + "].image" for index in ("0", "*")}
_EXTRAS = {
    ".spec.template.metadata.labels",
    "[.spec.template.spec.containers[]|{name,image,resources,env}]",
    "[.spec.template.spec.containers[]|{name:.name,image:.image}]",
}


def _body(read, kind, *, resource=_KIND):
    require(read and not read.problem and read.state == "nonempty")
    params = read.args
    require(params["kind"] == resource and endpoint_scope._NAME.fullmatch(params["namespace"]))
    require(not any(params.get(k) for k in ("label_selector", "field_selector")))
    state, text = turn_replay.visible_body(params, read.reply, read.name)
    require(state == "verified")
    data = query_review._object(text)
    if kind == "table":
        params = {**decision_columns._OPTIONAL, **params}
    require(query_review._classify(kind, params, data) == "nonempty")
    return data


def _created(text):
    require(
        type(text) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", text)
    )
    return datetime.fromisoformat(text)


def _visible(source):
    # Only the first token is a name. Require a single-token contract
    # for *every* other column before using the creation time or empty cell.
    data = _body(source, "table")
    paths = [part.partition(":")[2] for part in source.args["columns"].split(",")]
    require(paths[0] == _NAME and len(paths) == len(set(paths)))
    require({_CREATED, _BROKEN} <= set(paths) <= {_NAME, _CREATED, _BROKEN} | _IMAGES | _COUNTS)
    names = {}
    for row in data["rows"]:
        require(re.fullmatch(r"[ -~\t]+", row))
        cells = dict(zip(paths, row.split(), strict=True))
        name = endpoint_scope._name(cells[_NAME])
        require(name not in names and cells[_BROKEN] == "<none>")
        for col in _COUNTS & cells.keys():
            require(re.fullmatch(r"(?:0|[1-9][0-9]{0,9}|<none>)", cells[col]))
        names[name] = _created(cells[_CREATED])
    return names


def _selection(expr, names):
    # The upstream _projection reader has constrained the syntax. Only
    # interpret a closed list of exact names or literal alternatives.
    text = endpoint_query._compact(expr)
    head, _, tail = text.partition("{")
    paths = endpoint_query._fields("{" + tail)
    require(len(set(paths.values())) == len(paths))
    require(set(paths.values()) <= {_NAME, _CREATED, _MAP, _MAP + "[@]"} | _EXTRAS | _COUNTS)
    if head == ".items[]|":
        return paths, "all", None
    literals = [json.loads(m[0]) for m in endpoint_query._LITERAL.finditer(expr)]
    terms = literals[: head.count("@")]
    if head == ".items[]|select(.metadata.name|test(@))|":
        branches = endpoint_scope._branches(terms[0])
        require(all(endpoint_scope._matches(branches, name) for name in names))
        return paths, "pattern", None
    require(terms and head == ".items[]|select(" + "or".join([".metadata.name==@"] * len(terms)) + ")|")
    targets = {endpoint_scope._name(term) for term in terms}
    require(names <= targets)
    return paths, "names", targets


def _revisions(peer):
    data = _body(peer, "jq")
    expr = peer.args["jq_expr"]
    page = drift_metadata_followup._values(peer)
    require(page and page["named"] and data["scope"]["api_version"] == _VERSION)
    value, whole, key, selected, _ = drift_metadata_followup._projection(expr, _KIND)
    rows = data["results"]
    require(selected or len(rows) == data["total_items_processed"])
    names = {endpoint_scope._name(r[key]) for r in rows}
    paths, choice, targets = _selection(expr, names)
    require(len(set(paths.values()) & {_MAP, _MAP + "[@]"}) == 1)
    stamp = next((k for k, v in paths.items() if v == _CREATED), None)
    require(stamp)
    result = {}
    for row in rows:
        if whole and row[value] is not None:
            require(all(type(v) is str for v in row[value].values()))
        revision = (row[value] or {}).get(_KEY) if whole else row[value]
        if revision is not None:
            require(re.fullmatch(r"[1-9][0-9]{0,18}", revision) and int(revision) < 2**63)
        result[row[key]] = (_created(row[stamp]), revision)
    return choice, targets, result


def _match(visible, peer):
    try:
        selection, targets, values = _revisions(peer)
    except (ValueError, KeyError, TypeError, RecursionError):
        return {"state": "unverified"}
    shared = visible.keys() & values.keys()
    agree = {name for name in shared if visible[name] == values[name][0]}
    found = sum(values[name][1] is not None for name in agree)
    # Only explicit equality terms enumerate targets. A substring match,
    # a whole-namespace query or an old table alone gives no denominator.
    scope = {}
    if targets is not None:
        scope["explicit_targets"] = {
            "requested": len(targets),
            "in_original": len(targets & visible.keys()),
            "returned": len(values),
            "with_revision": sum(v is not None for _, v in values.values()),
        }
    return {
        "state": "compared",
        **scope,
        "selection": selection,
        "shown": len(values),
        "outside": len(values) - len(shared),
        "changed_creation": len(shared) - len(agree),
        "same_name_and_creation": len(agree),
        "with_revision": found,
        "without_revision": len(agree) - found,
        "unpaired_original": len(visible) - len(agree),
    }


def audit(history, archive):
    # Bind both the original and *all* candidate pages to their archive
    # positions before looking at any names, including the earlier ones.
    return _compare(history, drift_metadata_followup.audit(history, archive))


def _compare(history, origins):
    """Only use archive-bound origins from drift_metadata_followup.audit."""
    if not origins:
        return []
    reads = {
        pos["issued"]: drift_followup._read(pos, request, reply)
        for pos, request, reply in tool_coach._arrivals(history, latest_only=False)
    }
    rows = []
    for origin in origins:
        read = reads[origin["issued"]]
        row = {k: v for k, v in origin.items() if k != "peers"}
        row["resource"] = read.args["kind"]
        rows.append(row)
        if read.state in ("empty", "diagnostic"):
            row["state"] = read.state
            continue
        try:
            names = _visible(read)
        except (ValueError, KeyError, TypeError, RecursionError):
            row["state"] = "unverified"
            continue
        row.update(state="visible", shown=len(names), pages=[])
        for peer in origin["peers"]:
            after = reads[peer["issued"]]
            item = {k: v for k, v in peer.items() if k not in ("state", "values")}
            if not peer["same_selectors"]:
                item["state"] = "other_selectors"
            else:
                item.update(_match(names, after))
            row["pages"].append(item)
    return rows


def collect():
    counts, records = Counter(), {}
    for label, history, archive in redecision.histories():
        counts["runs"] += 1
        if rows := audit(history, archive):
            records[label] = rows
        for row in rows:
            counts.update(origins=1, shown=row.get("shown", 0))
            counts[row["resource"]] += 1
            counts[row["state"]] += 1
            for page in row.get("pages", ()):
                counts["pages"] += 1
                counts["page_" + page["state"]] += 1
                if page["state"] == "compared":
                    counts[page["phase"] + "_revision_observations"] += page["with_revision"]
    return {"counts": counts, "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - exceptions could contain private table rows
        sys.exit("Unable to verify metadata comparisons.")
