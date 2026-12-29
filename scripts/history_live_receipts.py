"""R201. Reconcile namespace-scoped query receipts before and after line filtering."""

import hashlib
import re
from collections import defaultdict
from datetime import datetime
from itertools import groupby

from scripts import history_live as t
from scripts import history_live_front as front

h, require = t.h, t.require
ALLOWED = {
    "pods",
    "deployments",
    "replicasets",
    "services",
    "endpointslices",
    "events",
    "endpoints",
    "logs",
}


def checksum(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_calls(d):
    calls = [h.get(f) for f in sorted(d.glob("[0-9][0-9].json"))]
    received = [h.get(f) for f in sorted((d / "observed").glob("[0-9][0-9].json"))]
    require(
        len(calls) <= 32 and [c["n"] for c in calls] == list(range(1, len(calls) + 1))
    )
    seen = defaultdict(set)
    usable = [c for c in calls if "digest" in c]
    require(len(usable) == len(received))
    complete = filtered = 0
    for c, r in zip(usable, received, strict=True):
        args = r["args"]
        op = " ".join(args["command"].split())
        require(op == c["op"] and op.split()[0] in ALLOWED)
        require(0 <= c["at"] <= 720 and re.fullmatch("[0-9a-f]{64}", c["digest"]))
        require(r["sha"] == checksum(r["data"]))
        seen[op].add(c["digest"])
        if args.get("include") or "skip" in args or "take" in args:
            filtered += 1
        else:
            payload = "" if r["data"] == "(no rows)" and c["bytes"] == 0 else r["data"]
            require(
                checksum(payload) == c["digest"]
                and len(payload.encode("utf-8")) == c["bytes"]
            )
            complete += 1
    return {
        "calls": len(calls),
        "failed": len(calls) - len(usable),
        "logs": sum(c["op"].startswith("logs ") for c in calls),
        "repeat": len(calls) - len({c["op"] for c in calls}),
        "filtered": filtered,
        "complete": complete,
    }, seen


def shared(left, right):
    common = left.keys() & right.keys()
    return {
        "shared": len(common),
        "identical": sum(len(left[op] | right[op]) == 1 for op in common),
    }


def exact_delivery(d, capture):
    """Find complete foreground log responses, including failures in the numbering."""
    calls = [
        h.get(p) for p in sorted(d.glob("??.json")) if re.fullmatch(r"[0-9]{2}", p.stem)
    ]
    raw = [c for c in calls if "digest" in c]
    visible = [h.get(p) for p in sorted((d / "observed").glob("[0-9][0-9].json"))]
    digest = checksum(capture)
    require(bool(capture) and len(raw) == len(visible))
    return [
        c["n"]
        for c, r in zip(raw, visible, strict=True)
        if c["op"].startswith("logs frontend-")
        and c["digest"] == digest == r["sha"]
        and r["data"] == capture
    ]


def live_pair(lab, row):
    """Check the lifecycle, call counts and ticket identity without exposing names."""
    case = row["case"]
    require(case in t.CASES and set(row["seats"]) == set(t.MODELS))
    scene = lab / row["slot"]
    summary = h.get(scene / "complete.json")
    require(summary["case"] == case)
    steps = (scene / "status").read_text(encoding="utf-8").splitlines()
    phases = [
        "preflight passed",
        "clean_slate ok",
        "settle ok",
        "inject ok",
        "confirm ok",
        "confirmed, waiting 600s",
        "collect",
        "ready",
        "restoring",
        "reset ok",
        "recovered",
    ]
    trail = [x.split(" ", 1)[1] for x in steps]
    require(not any(x.endswith(" failed") or x == "failed" for x in trail))
    require([x for x, _ in groupby(s for s in trail if s in phases)] == phases)
    stamps = [datetime.fromisoformat(x.split(" ", 1)[0]) for x in steps]
    lag = (
        stamps[trail.index("collect")] - stamps[trail.index("confirmed, waiting 600s")]
    ).total_seconds()
    require(lag >= 600)
    ticket = t.old.read_ticket(scene)
    capture = (scene / "front.txt").read_text(encoding="utf-8")
    seen = []
    starts = []
    pairs = {}
    for m in t.MODELS:
        d = lab / "seats" / row["seats"][m]
        t.old.verify_bytes(ticket.encode("utf-8"), d / "ticket.sha")
        start = float((d / "opened").read_text())
        starts.append(start)
        cli = h.get(d / "cli.json")
        old = summary["pair"][m]
        require(
            old["seat"] == row["seats"][m]
            and cli["model"] == m
            and cli["effort"] == "high"
        )
        require(old["submitted"] == cli["submitted"] and old["tokens"] == cli["usages"])
        counts, raw = check_calls(d)
        require(
            counts["calls"] == old["queries"]
            and counts["logs"] == old["logs"]
            and counts["failed"] == old["errors"]
            and counts["repeat"] == old["repeats"]
        )
        if cli["submitted"]:
            t.old.verify_bytes((d / "answer.md").read_bytes(), d / "receipt")
            end = float((d / "end").read_text())
            require(round(end - start, 2) == old["elapsed"])
        else:
            require(cli["timeout"])
        usage = None
        if len(cli["usages"]) == 1:
            u = cli["usages"][0]
            usage = [
                u["input_tokens"],
                u["output_tokens"],
                u.get("cached_input_tokens", 0),
            ]
        notes = d / "visible.jsonl"
        pairs[t.old.AUTHORS[m]] = {
            **counts,
            "exact_frontend_at": exact_delivery(d, capture),
            "seconds": old["elapsed"],
            "submitted": cli["submitted"],
            "attempts": cli["queries"],
            "notes": len(notes.read_text(encoding="utf-8").splitlines())
            if notes.exists()
            else 0,
            "usage": usage,
        }
        seen.append(raw)
    common = shared(*seen)
    require(
        common["shared"] == summary["common"]
        and common["identical"] == summary["same_all"]
    )
    require(round(max(starts) - min(starts), 2) == summary["start_diff"])
    since, until = [(scene / key).read_text().strip() for key in ("since", "until")]
    view = front.summarize(
        capture,
        since,
        until,
        h.get(scene / "obs.json"),
        allow_inversions=True,
    )
    return {
        "workers": pairs,
        "nominal": front.nominal_window(capture, h.get(scene / "obs.json")),
        "wait": lag,
        "collections": 1 + trail.count("retry collection"),
        "skew_ms": round(1000 * (max(starts) - min(starts)), 2),
        **common,
        "frontend": view,
    }


def verify(lab):
    lock = h.get(lab / "codes.json")
    require(set(lock) == {p.name for p in lab.glob("*.py")})
    require(
        all(
            hashlib.sha256((lab / k).read_bytes()).hexdigest() == v
            for k, v in lock.items()
        )
    )
    rows = h.get(lab / "roster.json")
    require([r["case"] for r in rows] == list(t.CASES))
    return {r["case"]: live_pair(lab, r) for r in rows}
