"""R291. Use only liveness rows to suggest where to look, never to assign a cause.

Each intervention in the sensitivity check removes one possible success from
one row. It does not reconstruct the order of individual probe observations.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts import ticket_probe_archive as archive

h, need = archive.h, archive.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "PROBE_CANDIDATES.json"
DIGEST = "1aa85fbd57a652935432cfc6f2907b6d32a7fded0b2b616da45241f0d45bcaa6"
RULES = ("failed", "slow", "guarded")


def usable(row):
    if row["status"] != "ok":
        return False
    n, s = row["success"], row["slow"]
    need(all(type(row[k]) is int for k in ("success", "slow", "failed", "unknown")))
    need(0 <= s <= n and row["failed"] == row["unknown"] == 0)
    return n >= 4


def choose(rows, rule):
    """Deliberately no case, window identity, business traffic, grade or target."""
    need(rule in RULES)
    sites = set()
    for r in rows:
        if r["status"] == "failed":
            need(type(r["failed"]) is int and r["failed"] > 0)
            sites.add(r["service"])
        elif usable(r) and rule != "failed":
            denominator = r["success"] + int(rule == "guarded")
            if 5 * r["slow"] >= 4 * denominator:
                sites.add(r["service"])
    return sorted(sites)


def perturb(rows):
    for i, r in enumerate(rows):
        if not usable(r):
            continue
        n, s = r["success"], r["slow"]
        for event, count in (("fast", n - s), ("slow", s)):
            if count:
                alt = dict(r, success=n - 1, slow=s - int(event == "slow"))
                yield i, event, [*rows[:i], alt, *rows[i + 1 :]]


def outcome(sites, target):
    truth = {target} if target is not None else set()
    return {
        "right_only": bool(truth) and sites == sorted(truth),
        "extra": sorted(set(sites) - truth),
        "multiple": len(sites) > 1,
        "silent": not sites,
    }


def inspect(item):
    rows = item["rows"]
    need(rows and all(isinstance(r["service"], str) and r["service"] for r in rows))
    candidates = {name: choose(rows, name) for name in RULES}
    target = item["target"]
    need(target is None or target in {r["service"] for r in rows})
    totals = Counter()
    changes = []
    for i, event, changed in perturb(rows):
        totals[event] += 1
        now = {name: choose(changed, name) for name in RULES}
        newly_short = not usable(changed[i])
        if now == candidates and not newly_short:
            continue
        deltas = {}
        for name, original in candidates.items():
            if original == now[name]:
                continue
            a, b = outcome(original, target), outcome(now[name], target)
            deltas[name] = {
                "after": now[name],
                "added_wrong": sorted(set(b["extra"]) - set(a["extra"])),
                "lost_target": target in original and target not in now[name],
                "lost_unique": a["right_only"] and not b["right_only"],
                "new_multiple": b["multiple"] and not a["multiple"],
                "lost_multiple": a["multiple"] and not b["multiple"],
            }
        changes.append(
            {
                "row": i + 1,
                "service": rows[i]["service"],
                "removed": event,
                "short": newly_short,
                "delta": deltas,
            }
        )
    return {
        "id": item["id"],
        "target": target,
        "candidates": candidates,
        "readable": sum(usable(r) for r in rows),
        "unavailable": dict(
            Counter(
                r["status"] if r["status"] != "ok" else "short"
                for r in rows
                if not usable(r)
            )
        ),
        "variants": dict(totals),
        "changes": changes,
    }


def group(items):
    cases = [inspect(x) for x in items]
    need(cases and len({x["id"] for x in cases}) == len(cases))
    scores = {}
    for rule in RULES:
        ratings = {}
        for key in ("intervention", "control"):
            results = [
                outcome(c["candidates"][rule], c["target"])
                for c in cases
                if (c["target"] is not None) == (key == "intervention")
            ]
            ratings[key] = {
                "n": len(results),
                **{
                    m: sum(bool(r[m]) for r in results)
                    for m in ("right_only", "extra", "multiple", "silent")
                },
            }
        deltas = [
            x["delta"][rule] for c in cases for x in c["changes"] if rule in x["delta"]
        ]
        ratings["deletions"] = {
            "changed": len(deltas),
            **{
                m: sum(bool(r[m]) for r in deltas)
                for m in (
                    "added_wrong",
                    "lost_target",
                    "lost_unique",
                    "new_multiple",
                    "lost_multiple",
                )
            },
        }
        scores[rule] = ratings
    return {
        "cases": cases,
        "scores": scores,
        "variants": sum(sum(c["variants"].values()) for c in cases),
        "short": sum(x["short"] for c in cases for x in c["changes"]),
        "readable": sum(c["readable"] for c in cases),
        "unavailable": dict(sum((Counter(c["unavailable"]) for c in cases), Counter())),
    }


def tickets(data):
    targets = data["summary"]["network"]
    windows = [
        {"id": k, "target": targets.get(k), "rows": paper["probe"]["rows"]}
        for k, paper in data["cases"].items()
    ]
    marks = data["summary"]["cases"]
    result = group(windows)
    result["sol_C"] = {
        k: marks[k]["C"]["causes"][site][0] for k, site in targets.items()
    }
    result["sol_C_usage"] = [
        sum(
            data["review"][j]["usage"][i]
            for j, t in data["review_jobs"].items()
            if t[1] == "C"
        )
        for i in range(3)
    ]
    return result


def derive():
    from scripts import probe_candidates_inputs as inputs

    return {
        "tickets": tickets(archive.check()),
        **{k: group(rows) for k, rows in inputs.groups().items()},
    }


def check():
    result = h.get(DOC)
    need(h.digest(result) == DIGEST and result == derive())
    return result


if __name__ == "__main__":
    for k, report in check().items():
        print(k, h.encode(report["scores"]))
