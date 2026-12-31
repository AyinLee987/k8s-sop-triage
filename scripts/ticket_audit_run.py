"""R405. Validate blind judgments and independent re-readings before matching truth."""

import math
import re
from collections import Counter
from statistics import median

from scripts import ticket_audit as t

h, need = t.h, t.need
DOC = t.DOC.with_name("TICKET_AUDIT_RUN.json")
DIGEST = "0f1534a0c0a8c3157db5159e949effc2d1e4f99fbbed02f5ff94deddbe0f1bbf"


def collect(root):
    return t.play(root)


def decode(plan, packet):
    return unpack(plan, packet, t.DIGEST, ("J", "P"))


def unpack(plan, packet, expected, arms):
    need(packet["input"] == expected)
    part = packet["part"]
    jobs = plan["jobs"]
    need(part["jobs"] == jobs and part["seal"] == plan["seal"])
    need(jobs.keys() == part["records"].keys() == plan["seal"].keys())
    rows, issues, elapsed, tokens = {}, Counter(), [], []
    for j, (k, a) in jobs.items():
        group = rows.setdefault(k, {})
        need(a in arms and a not in group)
        entry = part["records"][j]
        need(entry.keys() == {"issue", "time", "marks", "usage"})
        duration = entry["time"]
        need(
            type(duration) in (int, float) and math.isfinite(duration) and duration >= 0
        )
        elapsed.append(duration)
        usage = entry["usage"]
        if usage is not None:
            need(
                type(usage) is list
                and len(usage) == 3
                and all(type(n) is int and n >= 0 for n in usage)
                and usage[2] <= usage[0]
            )
            tokens.append(usage)
        pick, issue = entry["marks"], entry["issue"]
        if issue:
            need(issue in ("exit", "content", "events") and pick is None)
            issues[issue] += 1
        else:
            need(issue == "" and usage is not None and type(pick) is dict)
            fields = {"service", "sha"}
            if a == "J":
                fields.add("wrong")
                need(pick.get("wrong") in t.scoring.STEPS)
            need(pick.keys() == fields and pick["service"] in plan["names"])
            need(type(pick["sha"]) is str and re.fullmatch("[a-f0-9]{64}", pick["sha"]))
        group[a] = pick
    need(rows and all(set(x) == set(arms) for x in rows.values()))
    return rows, {
        "total": len(jobs),
        "valid": len(jobs) - sum(issues.values()),
        "issues": dict(issues),
        "costed": len(tokens),
        "tokens": [sum(q[i] for q in tokens) for i in range(3)],
        "seconds": round(sum(elapsed), 3),
        "median": median(elapsed),
    }


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return decode(t.verified(), packet)
