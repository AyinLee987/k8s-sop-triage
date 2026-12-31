"""R366. Predict stale Pod log targets using only completed earlier server batches."""

from __future__ import annotations

import json
import re

from scripts import liveness_prefix as source
from scripts import skip_review as prior

h, need = prior.h, prior.need
DOC = prior.DOC.with_name("POD_ABSENCE_PLAN.json")
DIGEST = "1e96881488772d3f9a2bb576c2bfd16bce2a7a429e1147bcc7b6085ab855b5d5"
WINDOWS = (0, 1, 2, 5)
NAMESPACE = "boutique"


def missing(call, name):
    # Operator-only history. A generic error sent to the model cannot establish this.
    if call.get("code") != 1 or not call.get("absent"):
        return False
    signature = (
        r'\(NotFound\): pods "'
        + re.escape(name)
        + r'" not found(?: in namespace "'
        + NAMESPACE
        + r'")?\s*$'
    )
    return bool(re.search(signature, call["detail"]))


def facts(call, reply):
    """Summarize the last delivery for future requests only, without a live lookup."""
    args = call["op"].split()
    if args[0] == "logs":
        if reply is not None:
            return {"found": {args[1]}}
        if missing(call, args[1]):
            return {"missing": {args[1]}}
    if call["op"] not in ("pods", "events") or reply is None:
        return {}
    if reply["args"] != {"command": call["op"]}:
        return {}
    if reply["data"] in ("(no rows)", ""):
        return {}
    items = [json.loads(x) for x in reply["data"].splitlines()]
    need(all(x["metadata"]["namespace"] == NAMESPACE for x in items))
    if args[0] == "pods":
        names = {x["metadata"]["name"] for x in items if x["kind"] == "Pod"}
        need(len(names) == len(items) and bool(names))
        return {"table": names}
    killed, deleted = set(), set()
    for x in items:
        need(x["kind"] == "Event")
        obj = x.get("involvedObject") or {}
        if obj.get("namespace") != NAMESPACE or not obj.get("uid"):
            continue
        if x.get("reason") == "Killing" and obj.get("kind") == "Pod":
            killed.add(obj["name"])
        if x.get("reason") == "SuccessfulDelete" and obj.get("kind") == "ReplicaSet":
            m = re.fullmatch(r"Deleted pod: ([a-z0-9.-]+)", x.get("message", ""))
            if m:
                deleted.add(m[1])
    return {"killed": killed, "deleted": deleted}


def evidence(history, name):
    """Return only the prior observations of this exact name. No session-wide labels."""
    result = {}
    for j, changes in enumerate(history, 1):
        for kind, names in changes.items():
            if kind == "table":
                result["table"] = j
                result["present"] = name in names
                if name in names:
                    result["found"] = j
            elif name in names:
                result[kind] = j
    return result


def alarms(past):
    found = past.get("found", 0)
    a = past.get("table", 0) > found and not past.get("present")
    k = past.get("killed", 0) > found
    d = past.get("deleted", 0) > found
    r = past.get("missing", 0) > found
    flags = {"A": a, "K": k, "AK": a and k, "D": a and k and d, "R": r}
    return [key for key, value in flags.items() if value]


def predict(transcript):
    log_rows, facts_seen, names, containers, gaps = [], [], {}, {}, []
    last = 0
    cut = {str(w): 0 for w in WINDOWS}
    for n, (call, wire, reply) in enumerate(transcript, 1):
        start = wire["began"]
        need(last <= start <= wire["encoded"] and n == call["n"])
        gap = start - last if last else 0
        gaps.append(gap)
        for w in WINDOWS:
            if gap >= w * 10**9:
                cut[str(w)] = n - 1
        args = wire["command"]
        if args[0] == "logs":
            need(2 <= len(args) <= 3)
            pod = args[1]
            service = pod.rsplit("-", 2)[0]
            need(service in source.archive.SERVICES)
            name = names.setdefault(pod, "P" + str(1 + len(names)))
            container = (
                "default"
                if len(args) == 2
                else containers.setdefault(args[2], "C" + str(1 + len(containers)))
            )
            past = {
                str(limit): evidence(facts_seen[:limit], pod)
                for limit in sorted(set(cut.values()))
            }
            signals = {w: alarms(past[str(limit)]) for w, limit in cut.items()}
            log_rows.append(
                {
                    "n": n,
                    "pod": name,
                    "service": service,
                    "container": container,
                    "prior": past,
                    "cut": cut.copy(),
                    "alerts": signals,
                }
            )
        facts_seen.append(facts(call, reply))
        last = wire["encoded"]
    return {"calls": len(facts_seen), "logs": log_rows, "gaps_ns": gaps}


def check(cases):
    for row in cases.values():
        gaps = row["gaps_ns"]
        need(0 < len(gaps) == row["calls"] <= 32 and gaps[0] == 0 and min(gaps) >= 0)
        last = 0
        for item in row["logs"]:
            n = item["n"]
            need(last < n <= len(gaps))
            last = n
            for w in WINDOWS:
                end = max(
                    (j for j, g in enumerate(gaps[:n]) if g >= w * 10**9), default=0
                )
                need(item["cut"][str(w)] == end < n)
                proof = item["prior"][str(end)]
                need(all(1 <= v <= end for k, v in proof.items() if k != "present"))
                need(item["alerts"][str(w)] == alarms(proof))
    return cases


def read(seat):
    numbered = source.s.audit.audit.prior.r.read_numbered
    calls = numbered(seat)
    wires = numbered(seat / "transport")
    replies = iter(numbered(seat / "observed"))
    log = source.s.audit.audit.log
    counts, _ = log.check_calls(seat)
    need(float((seat / "opened").read_text()) <= wires[0]["began"] / source.SECOND)
    need(wires[-1]["encoded"] / source.SECOND <= float((seat / "end").read_text()))
    stream = []
    for c, w in zip(calls, wires, strict=True):
        need(" ".join(w["command"]) == c["op"])
        need(w["command"][0] in log.ALLOWED)
        need(w["error"] is ("digest" not in c))
        r = None
        if "digest" in c:
            r = next(replies)
            need(r["sha"] == w["sha"] == log.checksum(r["data"]))
            need(r["args"]["command"].split() == w["command"])
        stream.append((c, w, r))
    need(not next(replies, None))
    return stream, counts


def archives(root):
    audits = {
        "287": (source.s.base.audit, source.archive.projection),
        "313": (source.s.audit, source.s.project),
        "316": (prior.policy.timing.audit, prior.policy.timing.audit.project),
        "318": (prior.policy.jitter.audit, prior.policy.jitter.audit.project),
    }
    for era, scenes, _, _, _ in prior.policy.sources():
        folder = root / ("isolated" + era)
        audit, project = audits[era]
        papers = audit.complete(folder)
        need(papers.keys() == scenes.keys())
        for r in audit.receipt(folder):
            k = r["case"]
            need(project(papers[k]) == scenes[k])
            seat = folder / "seats" / r["seats"]["A"]
            stream, counts = read(seat)
            need(counts == scenes[k]["observed"]["queries"])
            yield era + "-" + k, stream


def freeze(root):
    cases = {}
    for k, stream in archives(root):
        need(k not in cases)
        cases[k] = {"receipt": h.digest(stream), **predict(stream)}
    need(len(cases) == 19)
    return {"inputs": prior.policy.INPUTS, "cases": check(cases)}


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan["inputs"] == prior.policy.INPUTS)
    need(len(plan["cases"]) == 19)
    return check(plan["cases"])
