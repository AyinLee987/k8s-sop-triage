"""Audit the R233 Kubernetes/MCP boundary. Publish positions, never submitted commands."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime
from itertools import groupby
from pathlib import Path

from scripts import history_live_receipts as live
from scripts import log_retry_grade as grade
from triage import log_retry_feedback as rule

h, need = grade.h, grade.require
ROSTER = "6415c9076ed0b765e939c6e50d970508c4bfe5036b24afa1efe9eb241327826a"
RUNNER = "3ca8a8c3aedd61cc2677a210dd1e2a4b0a17fb88f9ceece247bfa69b9a2df1c4"
PROMPT = "e0e23268abddf684e6164e557beb6f7437c5729eabe1dcc0f50c9adee5e22bfe"
PHASES = (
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
)


def read_numbered(folder):
    files = sorted(folder.glob("[0-9][0-9].json"))
    need([p.stem for p in files] == [f"{k:02d}" for k in range(1, len(files) + 1)])
    return [h.get(p) for p in files]


def manifest(lab):
    roster = h.get(lab / "roster.json")
    need(h.digest(roster) == ROSTER)
    lock = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(lab.glob("*.py"))
    }
    need(h.digest(lock) == RUNNER and lock == h.get(lab / "codes.json"))
    need(
        (lab / "feedback.py").read_text(encoding="utf-8")
        == Path(rule.__file__).read_text(encoding="utf-8")
    )
    return roster


def verify_probes(lab):
    transport = h.get(lab / "probe.json")
    echo = h.get(lab / "echo.json")
    need(transport.keys() == echo.keys() == set(grade.ARMS))
    tests = {}
    for arm, values in echo.items():
        seat = lab / "seats" / values["seat"]
        cli = h.get(seat / "cli.json")
        need(
            cli["model"] == h.EXECUTOR and cli["effort"] == "high" and not cli["other"]
        )
        need(
            h.get(seat / "scope.json")
            == {"cfg": "config", "slot": "preflight", "arm": arm}
        )
        calls = read_numbered(seat)
        need(len(calls) == 1 and calls[0]["absent"] is True)
        rows = read_numbered(seat / "transport")
        expected = rule.feedback(arm, True)
        need(
            len(rows) == 1
            and rows[0]["error"] is True
            and rows[0]["sha"] == live.checksum(expected)
        )
        need(
            transport[arm][:2]
            == [live.checksum(expected), live.checksum(rule.ORIGINAL)]
        )
        need(
            values["echo"] is True
            and expected in (seat / "echo").read_text(encoding="utf8")
        )
        tests[arm] = True
    return tests


def verified_error(call, wire, arm):
    need(wire["error"] is True)
    absent = call.get("absent", False)
    if absent:
        need(
            rule.missing(
                call["op"].split(), call["code"], call["detail"].encode("ascii")
            )
        )
    else:
        need("detail" not in call)
    if "reply" in call:
        need(
            call["reply"] == rule.feedback(arm, absent)
            and wire["sha"] == live.checksum(call["reply"])
        )
    else:
        need(not absent)
    return "missing" if absent else "other"


def reconcile(folder, arm):
    """Strictly pair budgeted reads with the encoded MCP response, including errors."""
    calls = read_numbered(folder)
    receipts = iter(read_numbered(folder / "observed"))
    wires = read_numbered(folder / "transport")
    result = []
    ids = {}

    def alias(name):
        return ids.setdefault(name, len(ids) + 1)

    previous = 0
    uncharged = []
    for slot, w in enumerate(wires, 1):
        words = w["command"]
        need(0 <= previous <= w["began"] <= w["encoded"])
        previous = w["encoded"]
        if len(result) == len(calls) or calls[len(result)]["op"] != " ".join(words):
            need(w["error"] is True)
            uncharged.append(slot)
            continue
        c = calls[len(result)]
        i = c["n"]
        need(i == len(result) + 1)
        row = {
            "n": i,
            "wire": slot,
            "tool": words[0],
            "at_ms": round(c["at"] * 1000),
            "duration_ms": round(c["duration"] * 1000),
        }
        need(words[0] in live.ALLOWED)
        if words[0] == "logs":
            need(len(words) in (2, 3))
            row.update(pod=alias(words[1]), container=len(words) == 3)
        if "digest" not in c:
            row["state"] = verified_error(c, w, arm)
        else:
            obs = next(receipts, None)
            need(obs is not None and w["error"] is False)
            need(w["sha"] == obs["sha"] == live.checksum(obs["data"]))
            need(obs["args"]["command"].split() == words)
            need(not any(k in c for k in ("absent", "detail", "reply")))
            row["state"] = "ok"
            if words[0] == "pods":
                positive = []
                for s in obs["data"].splitlines():
                    if s == "(no rows)":
                        continue
                    pod = json.loads(s)
                    need(
                        pod["kind"] == "Pod"
                        and pod["metadata"]["namespace"] == "boutique"
                    )
                    need(bool(pod["metadata"]["uid"]))
                    positive.append(alias(pod["metadata"]["name"]))
                row["confirmed"] = positive
        result.append(row)
    need(len(result) == len(calls) and next(receipts, None) is None)
    return {"calls": result, "outside_budget": uncharged}


def protocol(scene):
    steps = (scene / "status").read_text(encoding="utf8").splitlines()
    trail = [s.split(" ", 1)[1] for s in steps]
    need(not any(s.endswith("failed") for s in trail))
    need(tuple(x for x, _ in groupby(s for s in trail if s in PHASES)) == PHASES)
    times = [datetime.fromisoformat(s.split(" ", 1)[0]) for s in steps]
    wait = (
        times[trail.index("collect")] - times[trail.index("confirmed, waiting 600s")]
    ).total_seconds()
    need(wait >= 600)
    return {"wait": wait, "collections": 1 + trail.count("retry collection")}


def event_context(folder):
    """Describe prior deliveries only. A Killing event alone does not establish absence."""
    observed = iter(read_numbered(folder / "observed"))
    table = None
    stopping = set()
    findings = []
    for call in read_numbered(folder):
        if "digest" in call:
            rec = next(observed)
            if call["op"] not in ("events", "pods") or rec["args"] != {
                "command": call["op"]
            }:
                continue
            objects = [
                json.loads(s) for s in rec["data"].splitlines() if s != "(no rows)"
            ]
            if call["op"] == "pods":
                table = {x["metadata"]["name"] for x in objects}
            else:
                for x in objects:
                    obj = x.get("involvedObject") or {}
                    if (
                        x.get("reason") == "Killing"
                        and obj.get("kind") == "Pod"
                        and obj.get("uid")
                    ):
                        stopping.add(obj["name"])
        elif call.get("absent"):
            pod = call["op"].split()[1]
            findings.append(
                [call["n"], None if table is None else pod in table, pod in stopping]
            )
    return findings


def from_folder(d, arm, submitted, capture, ticket, *, expected_prompt=PROMPT):
    need(h.get(d / "prompt-lock.json") == {"sha": expected_prompt})
    grade.live.old.verify_bytes(ticket.encode(), d / "ticket.sha")
    counts, seen = live.check_calls(d)
    cli = h.get(d / "cli.json")
    need(cli["model"] == h.EXECUTOR and cli["effort"] == "high")
    need(
        cli["submitted"] == submitted["submitted"]
        and cli["usages"] == submitted["tokens"]
    )
    need(
        [counts[k] for k in ("calls", "logs", "failed", "repeat")]
        == [submitted[k] for k in ("queries", "logs", "errors", "repeats")]
    )
    start = float((d / "opened").read_text())
    if cli["submitted"]:
        grade.live.old.verify_bytes((d / "answer.md").read_bytes(), d / "receipt")
        need(round(float((d / "end").read_text()) - start, 2) == submitted["elapsed"])
    usage = None
    if len(cli["usages"]) == 1:
        u = cli["usages"][0]
        usage = [u["input_tokens"], u["output_tokens"], u.get("cached_input_tokens", 0)]
    info = reconcile(d, arm)
    info["preceding"] = event_context(d)
    need(
        [x[0] for x in info["preceding"]]
        == rule.count_retries(info["calls"])["missing"]
    )
    info.update(
        frontend=live.exact_delivery(d, capture),
        seconds=submitted["elapsed"],
        submitted=cli["submitted"],
        timeout=cli["timeout"],
        usage=usage,
    )
    return info, seen, start


def shared_reads(views, order, archived):
    """The historical driver saved a pair check in launch order. Rebuild the triad."""
    need(len(order) == 3 and set(order) == views.keys())
    a, b = (views[key] for key in order[:2])
    pair = live.shared(a, b)
    need(
        pair["shared"] == archived["common"]
        and pair["identical"] == archived["same_all"]
    )
    need(
        archived["diffs"]
        == sorted(op for op in a.keys() & b.keys() if len(a[op] | b[op]) != 1)
    )
    commands = set.intersection(*(set(v) for v in views.values()))
    same = sum(
        len(set.union(*(v[key] for v in views.values()))) == 1 for key in commands
    )
    return len(commands), same


def observe(lab, row):
    case = row["case"]
    scene = lab / row["slot"]
    summary = h.get(scene / "complete.json")
    need(summary["case"] == case)
    timing = protocol(scene)
    capture = (scene / "front.txt").read_text(encoding="utf-8")
    ticket = grade.live.old.read_ticket(scene)
    views = {}
    times = []
    workers = {}
    for arm in grade.ARMS:
        name = row["seats"][arm]
        seat = lab / "seats" / name
        need(
            h.get(seat / "scope.json")
            == {"cfg": "config", "slot": row["slot"], "arm": arm}
        )
        rec = summary["pair"][arm]
        need(rec["seat"] == name)
        workers[arm], views[arm], start = from_folder(seat, arm, rec, capture, ticket)
        times.append(start)
    common, same = shared_reads(views, list(row["seats"]), summary)
    need(round(max(times) - min(times), 2) == summary["start_diff"])
    since, until = [(scene / f).read_text().strip() for f in ("since", "until")]
    obs = h.get(scene / "obs.json")
    front = live.front.summarize(capture, since, until, obs, allow_inversions=True)
    return {
        **timing,
        "workers": workers,
        "skew_ms": round(1000 * (max(times) - min(times)), 2),
        "common": common,
        "same": same,
        "frontend": front,
        "requests": obs["requests"],
    }


def recover(lab):
    rows = manifest(lab)
    return {
        "echo": verify_probes(lab),
        "scenes": {r["case"]: observe(lab, r) for r in rows},
    }


def summarize(info):
    rows = info["calls"]
    need(len(rows) <= 32 and 0 <= info["seconds"] <= 720)
    need(
        all(
            x["tool"] in live.ALLOWED
            and type(x["at_ms"]) is int
            and 0 <= x["at_ms"] <= 720000
            for x in rows
        )
    )
    need(
        sorted([r["wire"] for r in rows] + info["outside_budget"])
        == list(range(1, len(rows) + len(info["outside_budget"]) + 1))
    )
    counts = rule.count_retries(rows)
    kinds = Counter(r["state"] for r in rows)
    first = next(iter(counts["missing"]), None)
    return {
        **counts,
        "logs": sum(x["tool"] == "logs" for x in rows),
        "billed": len(rows),
        "uncounted": len(info["outside_budget"]),
        "other": kinds["other"],
        "ok": kinds["ok"],
        "switched": sum(s for _, _, _, s in counts["repeat"]),
        "first_after": rows[first]["tool"] if first and first < len(rows) else None,
        "submitted": info["submitted"],
        "timeout": info["timeout"],
        "seconds": info["seconds"],
    }
