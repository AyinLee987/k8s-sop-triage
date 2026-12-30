"""R275. Score scope changes and transport failures separately."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from scripts import impact_split as q

h, need = q.h, q.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "IMPACT_SPLIT.json"
DIGEST = "7db298e6b6c3e8aab5e58042d4ca43bc34e5db33e4f75eef872a63a4294f7d58"


def usage(log):
    events = [json.loads(line) for line in log.splitlines()]
    reconnect = sum(
        ev.get("type") == "error" and "reconnecting" in ev.get("message", "").lower()
        for ev in events
    )
    turns = [ev["usage"] for ev in events if ev["type"] == "turn.completed"]
    return reconnect, [
        sum(u.get(k, 0) for u in turns)
        for k in ("input_tokens", "output_tokens", "cached_input_tokens")
    ]


def costs(folder, rows):
    count = 0
    totals = []
    for j, row in rows.items():
        errors, used = usage((folder / j / "events.jsonl").read_bytes())
        if errors:
            need(row["issue"] and row["marks"] is None)
            count += 1
        if row["usage"] is not None:
            need(row["usage"] == used)
        totals.append(used)
    return {"reconnects": count, "total": [sum(v) for v in zip(*totals, strict=True)]}


def paired(a, b):
    if "missing" in (a, b):
        return "missing"
    if a == "move" and b == "keep":
        return "switch"
    if a == "keep" and b == "move":
        return "reversed"
    need(a == b and a in ("keep", "move"))
    return "constant_" + a


def groups(choices, keys):
    outcomes = {j: paired(choices[j, "slow"], choices[j, "both"]) for j in keys}
    return {
        "pairs": dict(Counter(outcomes.values())),
        "passed": sorted(j for j, v in outcomes.items() if v == "switch"),
        "slow": dict(Counter(choices[j, "slow"] for j in keys)),
        "both": dict(Counter(choices[j, "both"] for j in keys)),
    }


def score(rows):
    summary = q.summarize(rows)
    keys = [k for k, c in q.labels().items() if c.startswith("FL09")]
    out = {}
    for arm in q.ARMS:
        out[arm] = []
        for rep in (1, 2):
            decisions = {
                (k, m): q.decision(rows[j])
                for j, (k, m, a, r) in q.design().items()
                if a == arm and rep == r
            }
            details = groups(decisions, keys)
            need(
                details["passed"] == summary["scores"][arm]["trials"][rep - 1]["switch"]
            )
            out[arm].append(details["pairs"])
    return {**summary, "paired": out}


def recover(root):
    rows = q.execute(root)
    return {
        "rows": rows,
        "scores": score(rows),
        "usage": costs(root / "impact275a", rows),
    }


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and score(obj["rows"]) == obj["scores"])
    return obj
