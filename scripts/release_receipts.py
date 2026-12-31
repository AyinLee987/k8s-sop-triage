"""R353. Project only active and previous server limits, keeping ownership and readings separate."""

import re
from collections import Counter, defaultdict

from scripts import liveness_prefix as prior
from triage.holmes_io import parse_object
from triage.log_time import NS, timestamp_ns

inp, h, need = prior.inp, prior.h, prior.need
DOC = prior.DOC.with_name("RELEASE_RECEIPTS.json")
DIGEST = "e2349251f8951d176d09caa2b70ab80b7c21aec9315459e80072482f117cd46a"
TYPES = {"replicasets": "ReplicaSet", "pods": "Pod", "deployments": "Deployment"}
REV = "deployment.kubernetes.io/revision"
LIMITED = re.compile(
    r"(?i)nr_throttled|throttled_(?:usec|time)|container_cpu_cfs_throttled|cpu\.stat\b"
)
FIELD = re.compile(r'"cpu"\s*:\s*"(?:[0-9.]+m?)"')


def limit(spec):
    # CPU is a per-container limit. Never substitute the request or a sidecar.
    items = [v for v in spec.get("containers", []) if v.get("name") == "server"]
    if len(items) != 1:
        return False, None
    value = items[0].get("resources", {}).get("limits", {}).get("cpu")
    if isinstance(value, str) and re.fullmatch(r"[1-9]\d*m", value):
        return True, int(value[:-1])
    if isinstance(value, str) and re.fullmatch(r"[1-9]\d*", value):
        return True, int(value) * 1000
    return True, None


def controller(item, kind):
    refs = [
        v
        for v in item["metadata"].get("ownerReferences", [])
        if v.get("controller") is True
    ]
    if len(refs) != 1 or refs[0].get("kind") != kind:
        return None
    owner = refs[0]
    if owner.get("uid") and owner.get("name"):
        return owner["uid"], owner["name"]
    return None


def version(obj):
    raw = obj["metadata"].get("annotations", {}).get(REV)
    return int(raw) if type(raw) is str and re.fullmatch(r"[1-9]\d*", raw) else None


def identity(obj):
    m = obj["metadata"]
    need(m["namespace"] == "boutique" and m["uid"] and m["name"])
    return m["uid"], m["name"]


def unique(objects):
    index = {identity(o): o for o in objects}
    need(
        len(index)
        == len(objects)
        == len({i[0] for i in index})
        == len({i[1] for i in index})
    )
    return index


def copies(obj, n):
    return all(
        type(obj.get(k, {}).get("replicas")) is int and obj[k]["replicas"] == n
        for k in ("spec", "status")
    )


def analyze(sets, pods, deployments):
    rs = unique(sets)
    deps = unique(deployments)
    unique(pods)
    releases = defaultdict(list)
    instances = defaultdict(list)
    for r in sets:
        owner = controller(r, "Deployment")
        if owner and owner[1] in inp.NAMES:
            releases[owner[1]].append(r)
    for pod in pods:
        ref = controller(pod, "ReplicaSet")
        if ref in rs:
            instances[ref].append(pod)
    results = {}
    for name in inp.NAMES:
        record = results[name] = {
            "active": False,
            "created": None,
            "drop": False,
            "state": "no_active",
        }
        history = releases[name]
        live = [r for r in history if copies(r, 1)]
        if len(live) != 1 or not all(
            copies(other, 0) for other in history if other not in live
        ):
            continue
        current = live[0]
        present = instances[identity(current)]
        if len(present) != 1 or any(
            instances[identity(other)] for other in history if other is not current
        ):
            record["state"] = "pod_binding"
            continue
        pod = present[0]
        if pod["status"].get("phase") != "Running" or any(
            x["metadata"].get("deletionTimestamp") for x in (current, pod)
        ):
            record["state"] = "pod_inactive"
            continue
        named, declared = limit(pod["spec"])
        template, new = limit(current["spec"]["template"]["spec"])
        if not named or not template:
            record["state"] = "no_server"
            continue
        statuses = [
            s
            for s in pod["status"].get("containerStatuses", [])
            if s["name"] == "server"
        ]
        if len(statuses) != 1 or statuses[0].get("ready") is not True:
            record["state"] = "not_ready"
            continue
        owner = controller(current, "Deployment")
        top = deps.get(owner)
        rev = version(current)
        if deployments and (
            not top
            or version(top) != rev
            or limit(top["spec"]["template"]["spec"]) != (True, new)
        ):
            record["state"] = "deployment_conflict"
            continue
        now = timestamp_ns(current["metadata"].get("creationTimestamp"))
        record.update(
            active=True,
            created=None if now is None else now // NS,
            reported=top is not None,
            revision=rev,
            server=new,
            pod=declared,
        )
        if not rev:
            record["state"] = "no_revision"
            continue
        older = [
            r
            for r in history
            if r is not current
            and controller(r, "Deployment") == owner
            and version(r) == rev - 1
        ]
        if len(older) != 1:
            record["state"] = "no_previous"
            continue
        old = limit(older[0]["spec"]["template"]["spec"])[1]
        if old is None or new is None:
            record["state"] = "unknown_limit"
            continue
        record.update(old=old, lower=old > new)
        if declared != new:
            record["state"] = "pod_conflict"
            continue
        record.update(drop=old > new, state="lower" if old > new else "not_lower")
    # Publish within-case seconds only. All ties at one-second resolution remain ties.
    ref = max(
        (r["created"] for r in results.values() if r["created"] is not None), default=0
    )
    for r in results.values():
        if r["created"] is not None:
            r["created"] -= ref
    return results


def raw_prefix(folder, paper, meta):
    book = {}
    intro = prior.ticket(paper["ticket"], book)
    pages, _ = prior.accesses(folder, book)
    need(meta["delivered"] == h.digest([intro, pages]) and len(pages) == meta["kept"])
    read = prior.s.audit.audit.prior.r.read_numbered
    raw = read(folder / "observed")
    book = {}
    prior.ticket(paper["ticket"], book)
    need(inp.choices(pages) == list(range(1, len(pages) + 1)))
    raws = defaultdict(list)
    cleaned = defaultdict(list)
    intact = defaultdict(list)
    sources = {}
    counter = []
    for page, receipt in zip(pages, raw[: len(pages)], strict=True):
        i = page["号"]
        args = receipt["args"]
        need(inp.clean(h.encode(args), book) == page["参数"])
        data = receipt["data"]
        masked = inp.clean(data, book)
        pieces = inp.shorten(masked)
        need(pieces == page["回包"])
        if LIMITED.search(data):
            counter.append(i)
        tool = page["工具"]
        if tool not in TYPES:
            continue
        need(tool not in sources and args == {"command": tool})
        lines = data.splitlines()
        safe = masked.splitlines()
        count = 0
        start = 0
        for line, alias in zip(lines, safe, strict=True):
            original = parse_object(line)
            need(original["kind"] == TYPES[tool])
            raws[tool].append(original)
            need(masked.startswith(alias, start))
            if alias != "〔省略敏感字段行〕":
                item = parse_object(alias)
                cleaned[tool].append(item)
                edge = inp.LIMIT // 2
                if (
                    len(pieces) == 1
                    or start + len(alias) <= edge
                    or start >= len(masked) - edge
                ):
                    intact[tool].append(item)
                    count += 1
            start += len(alias) + 1
        sources[tool] = {
            "request": i,
            "raw": len(lines),
            "clean": len(cleaned[tool]),
            "intact": count,
            "smallest": min(map(len, safe)),
            "cpu_fragments": sum(len(FIELD.findall(part)) for part in pieces),
        }

    def summarize(table):
        return analyze(table["replicasets"], table["pods"], table["deployments"])

    first = summarize(raws)
    second = summarize(cleaned)
    last = summarize(intact)
    return {
        "requests": sources,
        "counters": counter,
        "services": first,
        "clean_changes": [k for k in first if first[k] != second[k]],
        "clean_drop": sorted(k for k, v in second.items() if v["drop"]),
        "intact_drop": sorted(k for k, v in last.items() if v["drop"]),
        "state": dict(Counter(v["state"] for v in first.values())),
    }


def collect(root):
    meta = prior.verified()
    output = {}
    for group, reader in (
        ("isolated287", prior.s.base.audit),
        (prior.s.FRESH, prior.s.audit),
    ):
        d = root / group
        papers = reader.complete(d)
        for row in reader.receipt(d):
            k = row["case"]
            seat = d / "seats" / row["seats"]["A"]
            need(k not in output)
            output[k] = raw_prefix(seat, papers[k], meta[k])
    need(output.keys() == meta.keys())
    return {"source": prior.DIGEST, "records": dict(sorted(output.items()))}


def verified():
    receipt = h.get(DOC)
    need(h.digest(receipt) == DIGEST and receipt["source"] == prior.DIGEST)
    return receipt["records"]
