"""Reconcile read replies, keeping the author's retrospective sealed during assessment."""

from __future__ import annotations

import re
from collections import Counter

from scripts import harness_session as h
from scripts import rollout_log_review as study

require = study.require
FILE = study.audit.FILE.with_name("ROLLOUT_LOG_REVIEW.json")


def checked(base, slot):
    version, arm = study.design()[slot]
    run = study.protocol(arm)
    folder = (base / slot).resolve()
    source = study.material(base.parent, version)
    record = h.get(folder / "public.json")
    require(source == h.get(folder / "source.json"))
    require(
        record["signature"]
        == h.digest([source, study.opening(source), study.command(folder, arm)])
    )
    entries = list(run.reader.replay(folder, source, paged=True))
    rows = [row for row, _ in entries]
    public = record["events"]
    require("final" not in public)
    if not record["assessment"]["issues"]:
        require(
            run.assessment(
                rows, {**public, "final": "sealed"}, record["ms"], record["code"]
            )
            == record["assessment"]
        )
    return source, record, entries


def unseal(base, slot):
    _, record, entries = checked(base, slot)
    require(not record["assessment"]["issues"])
    report = h.get(base / slot / "retrospective.json")["answer"]
    rows = [row for row, _ in entries]
    require(h.digest([rows, record["events"], report]) == record["lock"])
    h.safe(report)
    return report


def times(text):
    stamps = [
        v.split(" ", 1)[0]
        for v in text.splitlines()
        if re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ", v)
    ]

    def normalize(value):
        main, _, frac = value.rstrip("Z").partition(".")
        return main + "." + frac.ljust(9, "0") + "Z"

    if not stamps:
        return None
    return [min(stamps, key=normalize), max(stamps, key=normalize), len(stamps)]


def projection(base, slot, stage):
    """Expose exactly the available prefix, never the handoff's tool response."""
    require(stage in ("findings", "report"))
    source, public, entries = checked(base, slot)
    require(not public["assessment"]["issues"])
    current = {
        row["metadata"]["name"]: row["metadata"]["uid"]
        for row in source["resources"]["pods"]
    }
    events = [
        e
        for e in source["resources"]["events"]
        if e["involvedObject"].get("kind") == "Pod"
    ]
    missing = {
        e["involvedObject"]["name"]: e["involvedObject"]["uid"]
        for e in events
        if e["involvedObject"]["name"] not in current
    }
    require(not set(missing.values()) & set(current.values()))
    transitions = []
    for e in events:
        ref = e["involvedObject"]
        if e.get("reason") not in ("Started", "Killing", "Unhealthy"):
            continue
        require((current | missing)[ref["name"]] == ref["uid"])
        transitions.append(
            [ref["name"], e["reason"], e.get("firstTimestamp"), e.get("lastTimestamp")]
        )
    data = {
        "start": source["start"],
        "end": source["cut"],
        "current": current,
        "other": missing,
        "transitions": transitions,
        "actions": [],
    }
    calls = public["events"]["calls"]
    n = 0
    for (row, text), call in zip(entries, calls, strict=True):
        if row["tool"] == "handoff":
            if row["ok"]:
                name = row["arguments"]["stage"]
                data[name] = row["arguments"]["text"]
                if name == stage:
                    h.safe(h.encode(data))
                    return data
            continue
        n += 1
        args = row["arguments"]
        words = args.get("command", "").split()
        data["actions"].append(
            {
                "n": n,
                "batch": call["batch"],
                "args": args,
                "ok": row["ok"],
                "lines": row["lines"],
                "span": times(text) if words[:1] == ["logs"] else None,
                "pod": (
                    "current"
                    if words[1] in current
                    else "event_only"
                    if words[1] in missing
                    else "unrecognized"
                )
                if len(words) > 1 and words[0] == "logs"
                else None,
            }
        )
    raise ValueError("missing handoff")


def expose(action):
    # Disclose the service and covered span, never the Pod, filter text or response.
    words = action["args"]["command"].split()
    verb = words[0]
    require(verb in ("logs", "pods", "events", "replicasets", "services"))
    brief = {k: action[k] for k in ("n", "batch", "ok", "lines", "span", "pod")}
    brief.update(
        tool=verb,
        filtered="include" in action["args"],
        paged="skip" in action["args"],
        event=h.digest(action["args"]),
    )
    if verb == "logs":
        service = words[1].rsplit("-", 2)[0]
        require(
            service
            in {
                "checkoutservice",
                "frontend",
                "cartservice",
                "recommendationservice",
                "loadgenerator",
                "paymentservice",
                "currencyservice",
                "emailservice",
                "productcatalogservice",
                "shippingservice",
                "redis-cart",
                "adservice",
            }
        )
        brief["service"] = service
    return brief


def evidence(slot, before, after, public):
    require(before["actions"] == after["actions"][: len(before["actions"])])
    require(before["findings"] == after["findings"])
    version, arm = study.design()[slot]
    return {
        "slot": slot,
        "version": version,
        "arm": arm,
        "actions": list(map(expose, after["actions"])),
        "findings": {
            "note": h.digest(before["findings"]),
            "queries": len(before["actions"]),
        },
        "report": {"note": h.digest(after["report"]), "queries": len(after["actions"])},
        "assessment": public["assessment"],
        "ms": public["ms"],
        "usage": public["events"]["usage"],
    }


def repeats(actions):
    # Candidate only. Same-batch failures don't imply the author has seen the reply.
    failures = {}
    candidates = []
    for a in actions:
        key = a["event"]
        if key in failures and failures[key] < a["batch"] and not a["ok"]:
            candidates.append(a["n"])
        if not a["ok"]:
            failures.setdefault(key, a["batch"])
    return candidates


def summarize(data):
    require(list(data) == list(study.design()))
    usage = Counter()
    total = Counter()
    for slot, (version, arm) in study.design().items():
        record = data[slot]
        require(
            (record["slot"], record["version"], record["arm"]) == (slot, version, arm)
        )
        qa = record["actions"]
        assessment = record["assessment"]
        require(not assessment["issues"] and len(qa) == assessment["queries"] <= 8)
        require(assessment["errors"] == sum(not a["ok"] for a in qa))
        require([v["n"] for v in qa] == list(range(1, len(qa) + 1)))
        batches = [v["batch"] for v in qa]
        require(batches == sorted(batches))
        require(record["findings"]["queries"] + 1 == assessment["notes"][0])
        require(
            record["report"]["queries"] + 2 == assessment["notes"][1] == len(qa) + 2
        )
        require(assessment["times"][0] <= assessment["times"][1] <= 300000)
        require(0 <= record["ms"] - assessment["times"][1] <= 120000)
        usage.update(record["usage"])
        total.update(
            sessions=1,
            queries=len(qa),
            first=record["findings"]["queries"],
            errors=assessment["errors"],
            ms=record["ms"],
            repeats=len(repeats(qa)),
        )
        for a in qa:
            if a["tool"] != "logs":
                require(a["pod"] is None and a["span"] is None)
                continue
            require(a["pod"] in ("current", "event_only", "unrecognized"))
            total.update(logs=1)
            total[a["pod"]] += 1
            if a["span"]:
                lo, hi, n = a["span"]
                require(
                    0 < n <= a["lines"]
                    and times(lo + " a\n" + hi + " b")[:2] == [lo, hi]
                )
        for name in ("findings", "report"):
            require(re.fullmatch("[a-f0-9]{64}", record[name]["note"]))
            require(
                type(record[name]["substitution"]) is bool
                and type(record[name]["gap"]) is bool
            )
            total["substitutions"] += int(record[name]["substitution"])
            total["gap_noted"] += int(record[name]["gap"])
    return {"counts": dict(total), "usage": dict(usage)}


if __name__ == "__main__":
    print(h.encode(summarize(h.get(FILE))))
