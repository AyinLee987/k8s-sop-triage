"""R403. Compare reported error sets to two service-only reconstructions."""

STEPS = ("neither", "first", "second", "both")
METHODS = ("direct", "J_service", "P_service")


def _valid(row):
    name = row.get("service") if isinstance(row, dict) else None
    return isinstance(name, str) and name.strip() not in ("", "unknown")


def _earliest(mask):
    return mask & -mask


def _infer(a, b, service):
    return int(a["service"] != service) + 2 * (b["service"] != service)


def score(first, second, audits, labels):
    """Bits 1 and 2 denote incorrect service selections regardless of intent."""
    if not first.keys() == second.keys() == audits.keys() == labels.keys():
        raise ValueError("R403 ticket sets differ")
    missing = {a: [] for a in ("first", "second", "J", "P")}
    invalid = {a: [] for a in missing}
    truth, sent, predictions = {}, {}, {}
    hits = {"J": [], "P": []}
    for k in sorted(labels):
        if not _valid(labels[k]):
            raise ValueError("invalid R403 target")
        packet = (
            audits[k] if isinstance(audits[k], dict) else dict.fromkeys(hits, audits[k])
        )
        values = {
            "first": first[k],
            "second": second[k],
            "J": packet.get("J"),
            "P": packet.get("P"),
        }
        unusable = set()
        for arm, v in values.items():
            good = _valid(v)
            if arm in ("first", "second"):
                good = good and v.get("dispatch") in ("send", "hold")
            elif arm == "J":
                good = good and v.get("wrong") in STEPS
            if not good:
                (missing if v is None else invalid)[arm].append(k)
                unusable.add(arm)
        if unusable & {"first", "second"}:
            continue
        a, b = first[k], second[k]

        target = labels[k]["service"]
        truth[k] = _infer(a, b, target)
        sent[k] = int(a["dispatch"] == "send") + 2 * (b["dispatch"] == "send")
        if unusable:
            continue
        j, p = packet["J"], packet["P"]
        predictions[k] = {
            "direct": STEPS.index(j["wrong"]),
            "J_service": _infer(a, b, j["service"]),
            "P_service": _infer(a, b, p["service"]),
        }
        for arm, ids in hits.items():
            if packet[arm]["service"] == target:
                ids.append(k)

    common = set(predictions)
    errors = {k for k in common if truth[k]}
    wrong_send = {k for k in common if truth[k] & sent[k]}
    metrics = {}
    for method in METHODS:
        pred = {k: r[method] for k, r in predictions.items()}
        metrics[method] = {
            "exact": sorted(k for k in common if pred[k] == truth[k]),
            "first": sorted(
                k for k in errors if _earliest(pred[k]) == _earliest(truth[k])
            ),
            "first_send": sorted(
                k
                for k in wrong_send
                if _earliest(pred[k] & sent[k]) == _earliest(truth[k] & sent[k])
            ),
            "false_error": sorted(k for k in common - errors if pred[k]),
            "false_send": sorted(k for k in common - wrong_send if pred[k] & sent[k]),
        }

    def summary(keys):
        return {
            "n": len(keys),
            "ids": sorted(keys),
            "wrong_send": len(keys & wrong_send),
            **{
                method: {m: len(keys.intersection(ids)) for m, ids in sets.items()}
                for method, sets in metrics.items()
            },
        }

    groups = {
        step: summary({k for k in common if truth[k] == i})
        for i, step in enumerate(STEPS)
    }
    wrong = summary(errors)
    small = [step for step, g in groups.items() if g["n"] < 5]
    gate = {
        name: all(
            wrong["direct"][name] > wrong[baseline][name] for baseline in METHODS[1:]
        )
        for name in ("first", "exact")
    }
    gate["false_error"] = all(
        len(metrics["direct"]["false_error"]) <= len(metrics[m]["false_error"])
        for m in METHODS[1:]
    )
    gate["sample"] = not small
    return {
        "n": len(labels),
        "registered": len(truth),
        "missing": missing,
        "invalid": invalid,
        "common": summary(common),
        "errors": wrong,
        "groups": groups,
        "wrong_send": sorted(wrong_send),
        "service_hits": hits,
        "inconsistent": sorted(
            k for k, v in predictions.items() if v["direct"] != v["J_service"]
        ),
        "metrics": metrics,
        "small": small,
        "gate": gate,
        "passed": all(gate.values()),
    }
