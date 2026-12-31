"""R421. Account for completed turns with disallowed actions without accepting their answers."""

import json
from collections import Counter

from scripts import outer_review_run as run

h, need, t = run.h, run.need, run.t
DOC = t.DOC.with_name("OUTER_REVIEW_ACTIVITY.json")
DIGEST = "0bbc8ee870b2cb32459c53ff45910eae0428a1ed8e420bfea71edfd6e10c43a7"
KNOWN = ("request_user_input_async", "sleep", "exec")


def audit(events, record):
    actions = []
    bills = []
    for e in events:
        if e["type"] == "item.completed":
            item = e["item"]
            if item["type"] in ("tool_call", "mcp_tool_call"):
                name = item.get("tool")
                actions.append(name if name in KNOWN else "other")
        elif e["type"] == "turn.completed":
            u = e["usage"]
            bill = [
                u["input_tokens"],
                u["output_tokens"],
                u.get("cached_input_tokens", 0),
            ]
            need(all(type(v) is int and v >= 0 for v in bill) and bill[2] <= bill[0])
            bills.append(bill)
    need(not actions or record["issue"])
    if record["usage"] is not None:
        need(bills == [record["usage"]])
    return {
        "first_tool": actions[0] if actions else None,
        "calls": dict(Counter(actions)),
        "usage": bills[0] if len(bills) == 1 else None,
    }


def totals(items, part):
    need(set(items) == set(part["records"]) == set(part["jobs"]))
    out = {}
    for name in [*t.ARMS, "all", "excluded"]:
        ids = [
            j
            for j, (_, a) in part["jobs"].items()
            if name in (a, "all")
            or (name == "excluded" and part["records"][j]["issue"])
        ]
        used = [items[j]["usage"] for j in ids if items[j]["usage"] is not None]
        out[name] = {
            "n": len(ids),
            "reported_turns": len(used),
            "tokens": [sum(u[i] for u in used) for i in range(3)],
            "seconds": round(sum(part["records"][j]["time"] for j in ids), 3),
            "tools": {j: items[j]["first_tool"] for j in ids if items[j]["first_tool"]},
        }
    return out


def collect(root):
    packet = run.h.get(run.DOC)
    need(h.digest(packet) == run.DIGEST and t.play(root) == packet)
    part = packet["part"]
    items = {}
    for j, record in sorted(part["records"].items()):
        file = root / (t.FOLDER + "-one") / j / "events.jsonl"
        items[j] = audit(map(json.loads, file.read_bytes().splitlines()), record)
    return {"source": run.DIGEST, "items": items, "totals": totals(items, part)}


def verified():
    data = h.get(DOC)
    packet = h.get(run.DOC)
    need(h.digest(data) == DIGEST and data["source"] == run.DIGEST == h.digest(packet))
    need(data["totals"] == totals(data["items"], packet["part"]))
    return data
