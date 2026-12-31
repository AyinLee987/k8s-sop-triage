"""R408. What an alert triggered only by a service change would miss."""

from scripts import queue_score as queue
from scripts import ticket_audit_result as audit
from scripts import ticket_transfer_result as pilot

h, need = queue.h, queue.need
DOC = queue.DOC.with_name("UNCHANGED_CHECK.json")
DIGEST = "21ab1204a7ce9080b4badddc0c83e983440a9950fe34164722d48c5e9897117c"


def compare(first, follow, targets):
    """Each second-stage arm retains its own denominator and anonymous IDs."""
    need(first.keys() <= targets.keys() and follow.keys() <= targets.keys())
    sets = {
        f: []
        for f in (
            "missing",
            "same",
            "same_wrong",
            "same_wrong_send",
            "first",
            "second",
            "both",
        )
    }
    for k in sorted(follow):
        a, b = first.get(k), follow[k]
        if a is None or b is None:
            sets["missing"].append(k)
            continue
        need(
            all(
                isinstance(v["service"], str)
                and v["service"]
                and v["dispatch"] in ("send", "hold")
                for v in (a, b)
            )
            and targets[k]
        )
        x, y = a["service"], b["service"]
        if x == y:
            sets["same"].append(k)
            if x != targets[k]:
                sets["same_wrong"].append(k)
                if "send" in (a["dispatch"], b["dispatch"]):
                    sets["same_wrong_send"].append(k)
        else:
            error = (
                "first" if y == targets[k] else "second" if x == targets[k] else "both"
            )
            sets[error].append(k)
    valid = len(follow) - len(sets["missing"])
    return {
        "n": len(targets),
        "outside": sorted(targets.keys() - follow.keys()),
        "valid": valid,
        "changed": valid - len(sets["same"]),
        **sets,
    }


def _branches(rows, targets):
    first = {k: v["first"] for k, v in rows.items()}
    return {
        a: compare(first, {k: v[a] for k, v in rows.items()}, targets)
        for a in ("plain", "extra")
    }


def _false_alarms(path, reviews, targets):
    clean = set(path["same"]) - set(path["same_wrong"])
    out = {"n": len(clean)}
    for arm in ("J", "P"):
        available = {k for k in clean if reviews.get(k, {}).get(arm) is not None}
        flagged = []
        for k in sorted(available):
            v = reviews[k][arm]
            wrong = (
                (v["wrong"] != "neither")
                if arm == "J"
                else (v["service"] != targets[k])
            )
            if wrong:
                flagged.append(k)
        out[arm] = {"missing": sorted(clean - available), "false_error": flagged}
    return out


def collect():
    cases = queue.verified()["score"]["cases"]
    ticket_labels = pilot.verified()["labels"]
    tickets, _ = pilot.run.verified()
    checked = audit.verified()["score"]
    truth = {k: v["service"] for k, v in audit.first.verified()["labels"].items()}
    first, _ = audit.first.run.verified()
    follow, _ = audit.previous.run.verified()
    reviews, _ = audit.run.verified()
    current = {
        a: compare(first, {k: v[a] for k, v in follow.items()}, truth) for a in "ABDM"
    }
    path = current["A"]
    need(len(path["same"]) == 53 and not path["same_wrong"])
    need(path["same"] == checked["groups"]["neither"]["ids"])
    alarms = _false_alarms(path, reviews, truth)
    for arm, method in (("J", "direct"), ("P", "P_service")):
        need(alarms[arm]["false_error"] == checked["metrics"][method]["false_error"])
    return {
        "sources": [queue.DIGEST, pilot.DIGEST, audit.DIGEST],
        "R329": _branches(cases, {k: v["service"] for k, v in cases.items()}),
        "R386": _branches(tickets, {k: v["service"] for k, v in ticket_labels.items()}),
        "R405": current,
        "A_false_alarms": alarms,
    }


def verified():
    result = h.get(DOC)
    need(h.digest(result) == DIGEST and result == collect())
    return result
