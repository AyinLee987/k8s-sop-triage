"""Independent scoring for revalidated, immutable lookup transcripts."""

from __future__ import annotations

from collections import Counter

ARMS = ("original", "closed", "recovery")


def _matches(value, expected):
    if type(value) is not type(expected):
        return False
    if isinstance(value, list):
        return len(value) == len(expected) and all(_matches(x, y) for x, y in zip(value, expected))
    return value == expected


def _witnesses(key, rows):
    """Recheck the target observations and exact HTTP chain outside the reviewer."""
    slot, hop, added, items = key["actual"]
    before = [items[0] - (2 if added else 0), items[1]]
    known = {"before": before, "write": added, "order": items, "charge": 200 + 517 * sum(items)}
    hops = [["GET", "/product", 200]]
    if hop == "GET":
        hops.extend([["POST", "/cart", 302], ["GET", "/cart", 500]])
    else:
        hops.append(["POST", "/cart", 500])
    hops.append(["POST", "/cart/checkout", 200])
    ops = set()
    for row in rows:
        op, data = row["op"], row["reply"]
        if op == "http":
            valid = data.get("slot") == slot and _matches(data.get("hops"), hops)
        else:
            valid = op in known and _matches(data.get(slot), known[op])
        if not valid:
            raise ValueError("different target observation")
        ops.add(op)
    return any(set(required) <= ops for required in key["proofs"])


def grade(key, rows, answer):
    if len(rows) > 3 or type(answer) is not list or len(answer) != 4:
        raise ValueError("expected a four-field response and up to three calls")
    proof = _witnesses(key, rows)
    expected = key["expected"]
    actual = key["actual"]
    right = [_matches(v, k) for v, k in zip(answer, expected)]
    unknown = [i for i, k in enumerate(expected) if k is None]
    return {
        "queries": len(rows),
        "slot": right[0],
        "hop": right[1],
        "added": right[2],
        "order": right[3],
        "unknown_control": bool(unknown),
        "unsupported_claim": any(answer[i] is not None for i in unknown),
        "lucky_guess": any(_matches(answer[i], actual[i]) for i in unknown),
        "correct": all(right),
        "proof": proof,
        "accepted": all(right) and proof,
    }


def summarize(records, key):
    if not key or records.keys() != key.keys():
        raise ValueError("missing investigations")
    totals = {arm: Counter() for arm in ARMS}
    reasons = Counter()
    after_proof = 0
    changes = {arm: {"gained": 0, "lost": 0} for arm in ARMS[1:]}
    details = {}
    for ticket, record in records.items():
        history = record["original"]["rows"]
        enough = next((i for i in range(1, len(history) + 1) if _witnesses(key[ticket], history[:i])), None)
        if enough != record["diagnostic"]["enough_after"]:
            raise ValueError("proof boundary mismatch")
        if enough is not None:
            after_proof += len(history) - enough
        mark = record["diagnostic"]["first"]
        reasons[mark["reason"] if mark else "none"] += 1
        measured = {}
        for arm in ARMS:
            decision = record[arm]
            keep = decision.get("keep", len(history))
            added = decision.get("added", [])
            if (
                type(keep) is not int
                or not 0 <= keep <= len(history)
                or (arm != "recovery" and (added or keep != len(history)))
            ):
                raise ValueError("inconsistent comparison prefix")
            outcome = grade(key[ticket], history[:keep] + added, decision["answer"])
            outcome.update(additional=len(added), discarded=len(history) - keep)
            if arm != "original":
                before = measured["original"]["accepted"]
                changes[arm]["lost"] += int(before and not outcome["accepted"])
                changes[arm]["gained"] += int(not before and outcome["accepted"])
            totals[arm].update(outcome)
            measured[arm] = outcome
        details[ticket] = measured
    return {
        "queries_after_proof": after_proof,
        "tickets": len(key),
        "totals": totals,
        "changes": changes,
        "reasons": reasons,
    }, details
