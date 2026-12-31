"""R403. Lock choices, skipped calls and usage before calculating any outcomes."""

import math
import re
from collections import Counter
from statistics import median

from scripts import handoff_first as t

h, need = t.h, t.need
DOC = t.DOC.with_name("HANDOFF_FIRST_RUN.json")
DIGEST = "8957cfeecfd3c33f84ddf9bb61ae12d0d7de8b999ab35066ca6fece4385045a1"


def collect(root):
    return t.play(root)


def unpack(plan, packet, expected):
    need(packet["input"] == expected)
    part = packet["part"]
    need(part["jobs"] == plan["jobs"] and part["seal"] == plan["seal"])
    need(part["records"].keys() == part["jobs"].keys())
    answers = {}
    issues = Counter()
    times = []
    usage = []
    for j, (k, arm) in part["jobs"].items():
        row = part["records"][j]
        need(row.keys() == {"time", "issue", "marks", "usage"})
        elapsed = row["time"]
        need(type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0)
        times.append(elapsed)
        use = row["usage"]
        if use is not None:
            need(
                len(use) == 3
                and all(type(x) is int and x >= 0 for x in use)
                and use[0] >= use[2]
            )
            usage.append(use)
        status = row["issue"]
        obj = row["marks"]
        if status:
            need(status in ("events", "content", "exit") and obj is None)
            issues[status] += 1
        else:
            need(status == "" and use is not None and type(obj) is dict)
            need(
                obj.keys() == {"service", "dispatch", "sha"}
                and re.fullmatch("[a-f0-9]{64}", obj["sha"])
            )
            need(
                obj["service"] in plan["names"] and obj["dispatch"] in ("send", "hold")
            )
        groups = answers.setdefault(k, {})
        need(arm not in groups)
        groups[arm] = obj
    return answers, {
        "total": len(times),
        "valid": len(times) - sum(issues.values()),
        "issues": dict(issues),
        "costed": len(usage),
        "tokens": [sum(x[i] for x in usage) for i in range(3)],
        "seconds": round(sum(times), 3),
        "median": median(times),
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    all_rows, usage = unpack(t.verified(), d, t.DIGEST)
    need(len(all_rows) == usage["total"] == 90)
    return {k: v["first"] for k, v in all_rows.items()}, usage
