"""Check all R390 replies against the precommitted sequence before joining labels."""

import math
import re
from statistics import median

from scripts import startup_review as t

h, need = t.h, t.need
DOC = t.DOC.with_name("STARTUP_REVIEW_RUN.json")
DIGEST = "25bdfe10d8b2257cdbe8d09a8418b0bc75dc59b01fb8aa7adadb4eb232c3a614"


def collect(root):
    return t.play(root)


def unpack(plan, packet, *, expected_input=t.DIGEST, actions=None):
    need(packet["input"] == expected_input)
    part = packet["part"]
    need(part["jobs"] == plan["jobs"] and part["seal"] == plan["seal"])
    need(part["records"].keys() == part["jobs"].keys())
    names = plan["names"]
    answers = {}
    issues = {}
    times = []
    token = []
    for j, (key, arm) in part["jobs"].items():
        row = part["records"][j]
        need(row.keys() == {"marks", "time", "usage", "issue"})
        use = row["usage"]
        elapsed = row["time"]
        need(type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0)
        times.append(elapsed)
        if use is not None:
            need(
                len(use) == 3
                and all(type(x) is int and x >= 0 for x in use)
                and use[2] <= use[0]
            )
            token.append(use)
        result = row["marks"]
        if row["issue"]:
            need(result is None and row["issue"] in ("exit", "content", "events"))
            issues[j] = row["issue"]
        else:
            need(row["issue"] == "" and use is not None and type(result) is dict)
            if actions is None:
                need(result.keys() == {"pick", "wrong", "approve", "sha"})
                need(
                    result["pick"] in [*names, "unknown"]
                    and result["wrong"] in t.w.STEPS
                )
                need(result["approve"] in ["yes", "no"])
            else:
                need(result.keys() == {"action", "sha"} and result["action"] in actions)
            need(re.fullmatch(r"[a-f0-9]{64}", result["sha"]))
        group = answers.setdefault(key, {})
        need(arm not in group)
        group[arm] = result
    return answers, {
        "total": len(times),
        "valid": len(times) - len(issues),
        "issues": issues,
        "costed": len(token),
        "tokens": [sum(u[i] for u in token) for i in range(3)],
        "seconds": round(sum(times), 3),
        "median": median(times),
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return unpack(t.verified(), data)
