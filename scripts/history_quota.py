"""R204. Check which archived tool messages corroborate a reduced CPU quota.

Restricted to the pinned HolmesGPT fixture layouts. ReplicaSet names match
the observed Pod spelling, not UIDs. No per-request or container attribution.
"""

import hashlib
import re
from collections import defaultdict
from datetime import datetime

from scripts import history_cross as cross
from triage import cfs_citations, tool_evidence
from triage import holmes_io as io
from triage import trajectory as tr

h, require = cross.h, cross.require
MANIFEST = "75cc7de623a0ef9b159e28f8d25b5fd067caab1262cbf838f22b2877d2914883"
REV = "deployment.kubernetes.io/revision"


def millis(value):
    if value is None:
        return None
    require(isinstance(value, str) and re.fullmatch("[1-9][0-9]*m", value))
    return int(value[:-1])


def merge(obj, **fields):
    for name, value in fields.items():
        if value is not None:
            require(obj.setdefault(name, value) == value)


def template(target, row):
    """Merge only returned values. Aliases were checked against archived jq queries."""
    rev = row.get(
        "rev",
        row.get("gen", (row.get("annotations") or {}).get(REV, row.get("revision"))),
    )
    count = row.get("replicas")
    require(count is None or type(count) is int and count >= 0)
    merge(
        target,
        revision=int(rev) if rev else None,
        created=row.get("created"),
        count=count,
    )
    items = row.get(
        "containers",
        row.get("img", row.get("res", (row.get("spec") or {}).get("containers"))),
    )
    if type(items) is list:
        names = [c.get("name", c.get("n", c.get("c"))) for c in items]
        require(len(names) == len(set(names)) and all(names))
        merge(target, names=names)
        for name, c in zip(names, items, strict=True):
            if name != "server":
                continue
            resources = c.get("resources", c.get("res", c.get("r"))) or {}
            limits = c.get("limits") or resources.get("limits") or {}
            merge(target, server=millis(c.get("cpu", limits.get("cpu"))))
    # A first-container projection is not sufficient to confirm the container name.
    limits = row.get("limits")
    if type(limits) is list:
        limits = limits[0]
    merge(target, first=millis(row.get("cpu_lim", (limits or {}).get("cpu"))))
    if target.get("names", [None])[0] == "server" and "server" in target:
        merge(target, first=target["server"])


def pair(records):
    if len(records) != 2:
        return None
    if any("count" not in item for item in records.values()):
        return None
    (old, a), (new, b) = sorted(records.items(), key=lambda p: p[1]["count"])
    if a["count"] != 0 or b["count"] != 1:
        return None
    mode = None
    if "created" in a and "created" in b:
        if datetime.fromisoformat(a["created"]) >= datetime.fromisoformat(b["created"]):
            return None
        mode = "date"
    if "revision" in a and "revision" in b:
        if a["revision"] + 1 != b["revision"]:
            return None
        mode = "revision"
    if not mode:
        return None
    key = "server" if "server" in a and "server" in b else "first"
    if key not in a or key not in b:
        return None
    return old, new, mode, key, a[key], b[key]


def calls(data):
    history = io.evidence_history(data)
    req, replies = io.completed_tools(history)
    turns = [m for m in history if m["role"] == "assistant"]
    ids = [c["id"] for m in turns for c in m.get("tool_calls") or []]
    issues = {}
    events = tr.observation_events(data, conflicts=issues)
    require(
        not io.tool_history_problem(data) and io.replay_counts_match(data, len(turns))
    )
    require(
        len(ids) == len(events) == len(data["tool_calls"])
        and set(ids) == replies.keys() == req.keys()
    )
    pages = cfs_citations._pages(data, tr.review(data))
    require(bool(pages))
    rs = []
    metrics = defaultdict(list)
    for entry, e in zip(data["tool_calls"], events, strict=True):
        if e["tool"] not in ("boutique_pod_metrics", "kubernetes_jq_query"):
            continue
        cid = entry["tool_call_id"]
        p = tr._arguments(req[cid])
        is_metric = e["tool"] == "boutique_pod_metrics"
        if not is_metric and (p or {}).get("kind") != "replicasets":
            continue
        msg = replies[cid]
        body = tr._log_body(msg["content"])
        require(
            e["status"] == "success"
            and e["call"] not in issues
            and e["visible_from"] == e["turn"] + 1 <= len(turns)
        )
        require(not tool_evidence.problem(entry, p, msg, body, compare_archive=True))
        position = [ids.index(cid) + 1, e["turn"], e["visible_from"]]
        if is_metric:
            for row, pod, loc in pages:
                if loc["call"] != e["call"]:
                    continue
                require(
                    position[0] == loc["issued"] and position[2] == loc["visible_from"]
                )
                metrics[row["service"]].append(
                    (
                        position,
                        pod,
                        row["throttled_periods"],
                        row["periods"],
                        p["window_seconds"],
                    )
                )
        else:
            obj = io.parse_object(body)
            scope = obj["scope"]
            require(
                scope["resource"] == "replicasets"
                and scope["namespace"] == p["namespace"] == "boutique"
            )
            require(
                not obj["stderr"]
                and not obj["notes"]
                and len(obj["results"]) == obj["matches_found"]
            )
            rs.append((position, obj["results"]))
    return sorted(rs), metrics, len(turns)


def evidence(rs, readings, service):
    records = defaultdict(dict)
    version = None
    for pos, items in rs:
        for item in items:
            name = item.get("name", item.get("rs"))
            if re.fullmatch(re.escape(service) + r"-[a-z0-9]{8,10}", name):
                template(records[name], item)
        match = pair(records)
        if match:
            _, new, mode, key, old_m, new_m = match
            if version is None or key == "server" and version["container"] != "server":
                version = {
                    "at": pos,
                    "ordering": mode,
                    "container": key,
                    "old_m": old_m,
                    "new_m": new_m,
                }
    metric = None
    linked = False
    if readings:
        pos, pod, hit, total, span = min(readings, key=lambda t: t[0][2])
        require(
            type(span) is int and span > 0 and all(p == pod for _, p, *_ in readings)
        )
        require(
            type(hit) is int and type(total) is int and 0 <= hit <= total and total > 0
        )
        require(all((n > 0) == (hit > 0) for _, _, n, _, _ in readings))
        metric = {"at": pos, "hit": hit, "total": total, "window": span}
        if version:
            linked = bool(re.fullmatch(re.escape(new) + r"-[a-z0-9]{5}", pod))
    if version:
        require(pair(records) is not None)
    return {"version": version, "metric": metric, "name_link": linked}


def cart_link(data):
    """In the disputed handoff, also require a visible, matching creation event."""
    history = io.evidence_history(data)
    req, replies = io.completed_tools(history)
    ids = [
        c["id"]
        for m in history
        if m["role"] == "assistant"
        for c in m.get("tool_calls") or []
    ]
    events = tr.observation_events(data)
    pages = cfs_citations._pages(data, tr.review(data))
    (pod,) = [p for r, p, _ in pages if r["service"] == "cartservice"]
    name = pod.rsplit("-", 1)[0]
    for entry, e in zip(data["tool_calls"], events, strict=True):
        cid = entry["tool_call_id"]
        p = tr._arguments(req[cid])
        if e["tool"] != "kubernetes_jq_query" or (p or {}).get("kind") != "events":
            continue
        msg = replies[cid]
        body = tr._log_body(msg["content"])
        require(
            e["status"] == "success"
            and not tool_evidence.problem(entry, p, msg, body, compare_archive=True)
        )
        obj = io.parse_object(body)
        require(
            obj["scope"]["namespace"] == p["namespace"] == "boutique"
            and obj["scope"]["resource"] == "events"
        )
        matches = [
            v
            for v in obj["results"]
            if v.endswith(f" ReplicaSet/{name} SuccessfulCreate 1x Created pod: {pod}")
        ]
        if len(matches) == 1:
            return [ids.index(cid) + 1, e["turn"], e["visible_from"]]
    return None


def collect():
    files = {}
    papers = cross.task.archive()
    for batch, cases in cross.old.BATCHES.items():
        for s, p in papers.items():
            if s.startswith(cases) and cross.edit.secondaries(p):
                files[s] = cross.task.archive_check.ROOT / batch / (s + ".json")
    require(
        h.digest(
            {
                s: hashlib.sha256(files[s].read_bytes()).hexdigest()
                for s in sorted(files)
            }
        )
        == MANIFEST
    )
    out = {}
    for s, path in sorted(files.items()):
        p = papers[s]
        data = io.read_response(path)
        rs, metrics, turns = calls(data)
        for i in cross.edit.secondaries(p):
            item = p["list"][i - 1]
            (service,) = tr.object_services(item["object"])
            record = evidence(rs, metrics[service], service)
            if s == "FL08-r3":
                record["creation"] = cart_link(data)
            out[f"{s}.{i}"] = {
                "turns": turns,
                "field": item["mechanism"],
                "ticket_seconds": data["before"]["seconds"],
                **record,
            }
    return out


# Review after extraction. Match the statements by substance (not the mechanism field).
BUSINESS = {
    "FL04-r2.3",
    "FL08-r3.2",
    "FV02-r1.2",
    "FV02-r2.2",
    "FV02-r3.3",
    "FV07-r2.2",
    "FV07-r3.2",
}
SIDECAR = {"FL04-r2.2", "FV08-r2.2"}


def grade(data):
    from scripts import history_cross_score as prior

    ref = cross.old.reference()
    keys = {f"{s}.{i}" for s, i in ref}
    require(keys == data.keys() and BUSINESS | SIDECAR <= keys)
    actual = {f"{s}.{i}" for s, i in prior.matches()}
    require(actual == BUSINESS | {"FV07-r1.2"})
    proposed = {f"{s}.{i}" for s, groups in cross.routes().items() for i in groups["E"]}
    ready = {}
    flags = defaultdict(set)
    for k, row in data.items():
        version, metric = row["version"], row["metric"]
        require(
            type(row["name_link"]) is bool
            and (not row["name_link"] or (version and metric))
        )
        for r in (metric, version):
            if r:
                idx, request, seen = r["at"]
                require(
                    all(type(a) is int and a > 0 for a in (idx, request, seen))
                    and request + 1 == seen <= row["turns"]
                )
        if row["field"] == "cpu":
            flags["field"].add(k)
        if metric:
            require(
                0 <= metric["hit"] <= metric["total"]
                and metric["total"] > 0
                and 0 < metric["window"] < row["ticket_seconds"]
            )
            if metric["hit"] > 0:
                flags["nonzero"].add(k)
        if version:
            require(
                version["ordering"] in ("date", "revision")
                and version["container"] in ("server", "first")
            )
            require(min(version["old_m"], version["new_m"]) > 0)
            if version["old_m"] > version["new_m"]:
                if version["container"] == "first":
                    flags["unnamed_drop"].add(k)
                else:
                    flags["named_drop"].add(k)
                    if row["name_link"] and k in flags["nonzero"]:
                        flags["both"].add(k)
                        ready[k] = max(metric["at"][2], version["at"][2])
    return {
        "at": ready,
        "flags": {
            k: {
                "count": len(z),
                "matched": len(actual & z),
                "others": sorted(z - actual),
                "proposed": sorted(z & proposed),
            }
            for k, z in sorted(flags.items())
        },
    }


if __name__ == "__main__":
    records = h.get(cross.ROOT / "HOLMES_QUOTA.json")
    require(records == collect())
    print(h.encode(grade(records)))
