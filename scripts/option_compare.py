"""R330 public provenance checks and descriptive, within-ticket comparisons."""

import re
from math import comb

from scripts import option_sessions as a

h, need = a.h, a.need


def _check_part(part, rows, origins):
    jobs, records = part["jobs"], part["records"]
    need(jobs.keys() == records.keys())
    pending = {(k, origin) for k in rows for origin in origins}
    for j, key in jobs.items():
        need(isinstance(key, list) and len(key) == (1 if origins == ("first",) else 2))
        slot = (key[0], key[1] if len(key) == 2 else "first")
        need(slot in pending)
        pending.remove(slot)
        k, origin = slot
        entry = rows[k][origin]
        marks = records[j]["marks"]
        need((entry is None) == (marks is None) == bool(records[j]["issue"]))
        if entry is None:
            continue
        need(
            all(
                field in marks and field in entry and marks[field] == entry[field]
                for field in ("sha", "service", "dispatch")
            )
        )
        need(re.fullmatch("[a-f0-9]{64}", entry["sha"]))
        need(entry["dispatch"] in ("send", "hold") and type(entry["order"]) is bool)
        # Only the fresh schedules stored an independent order observation.
        if origin in a.ARMS:
            need(marks.get("order") is entry["order"])
    need(not pending)


def audit(src, prior, previous):
    """Bind the five columns to public receipts, without examining R329 labels."""
    lock = h.get(a.DOC)
    need(h.digest(lock) == src["base"] == a.DIGEST)
    need(h.digest(prior) == previous["source"] == lock["registration"] == a.s.DIGEST)
    last, fresh, rows = previous["last"], src["order"], src["rows"]
    need(h.digest(last) == lock["prior"])
    need(last["jobs"] == prior["order"] and last["seal"] == prior["continuation"])
    need(h.encode(fresh["jobs"]) == h.encode(lock["jobs"]))
    need(fresh["seal"] == lock["seal"])
    shapes = fresh["seal"]["shapes"]
    need(shapes["S"] == last["seal"]["shape"] and shapes["S"] != shapes["E"])
    need(rows.keys() == lock["prefixes"].keys())
    need(all(set(r) == set(a.ORIGINS) for r in rows.values()))
    _check_part(prior["first"], rows, ("first",))
    _check_part(last, rows, a.s.BRANCHES)
    _check_part(fresh, rows, a.ARMS)
    return {
        origin: {
            "n": len(rows),
            "missing": sum(r[origin] is None for r in rows.values()),
            "order": sum(
                r[origin] is not None and r[origin]["order"] for r in rows.values()
            ),
        }
        for origin in a.ORIGINS
    }


def _binary(ids, positive):
    left = {k for k in ids if positive(k, 0)}
    right = {k for k in ids if positive(k, 1)}
    x, y = len(left - right), len(right - left)
    # Exact two-sided sign test conditional on discordant pairs. With none, p = 1.
    tail = sum(comb(x + y, i) for i in range(min(x, y) + 1))
    return {
        "left": len(left),
        "right": len(right),
        "left_only": x,
        "right_only": y,
        "left_only_cases": sorted(left - right),
        "right_only_cases": sorted(right - left),
        "both": len(left & right),
        "neither": len(ids) - len(left | right),
        "net": y - x,
        "p_two_sided": min(1.0, 2 * tail / (2 ** (x + y))),
    }


def _compare(rows, truth, left, right):
    pairs = {}
    missing = {"left": [], "right": [], "both": []}
    for k in sorted(rows):
        x, y = rows[k][left], rows[k][right]
        if x is None or y is None:
            missing["both" if x is y else "left" if x is None else "right"].append(k)
        else:
            pairs[k] = (x, y)

    def hit(k, side):
        return pairs[k][side]["service"] == truth[k]["service"]

    def wrong_send(k, side):
        return pairs[k][side]["dispatch"] == "send" and not hit(k, side)

    changed = [k for k, (x, y) in pairs.items() if x["service"] != y["service"]]
    return {
        "n": len(rows),
        "paired": len(pairs),
        "missing": missing,
        "changed": len(changed),
        "changed_cases": changed,
        "hits": _binary(pairs, hit),
        "wrong_send": _binary(pairs, wrong_send),
    }


def contrast(rows, truth):
    """Compare assigned arms on complete pairs only. Net is right minus left."""
    need(rows and rows.keys() == truth.keys())
    return {
        f"{left}_to_{right}": _compare(rows, truth, left, right)
        for left, right in (("S", "E"), ("extra", "S"), ("extra", "E"))
    }
