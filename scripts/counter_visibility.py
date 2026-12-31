"""R345. Count observable positive Pod counters without combining their values."""

from collections import Counter

ARMS = ("A", "B", "C")
STATES = ("no_request", "no_reading", "no_positive", "redacted", "clipped", "visible")


def _service(pages, service):
    # Keep page identities until after comparing the three excerpts. Multiple pods
    # of one service on a page still supply just one service-level observation.
    seen = {key: set() for key in ("requests", "valid", "positive", "clean", *ARMS)}
    for page in pages:
        request = page["issued"]
        seen["requests"].add(request)
        for name, n, d, clean, a, b, c in page["rows"]:
            if name != service or n is None or d is None or d <= 0 or n < 0:
                continue
            seen["valid"].add(request)
            if n == 0:
                continue
            seen["positive"].add(request)
            for key, retained in zip(("clean", *ARMS), (clean, a, b, c), strict=True):
                if retained:
                    seen[key].add(request)
    state = next(
        (
            reason
            for key, reason in zip(
                ("requests", "valid", "positive", "clean", "A"),
                STATES[:-1],
                strict=True,
            )
            if not seen[key]
        ),
        "visible",
    )
    return {"state": state, **{k: sorted(v) for k, v in seen.items()}}


def _summary(items):
    """Unprefixed counts use report-service pairs. page_* uses request-service pairs."""
    result = {"n": len(items)}
    for key in ("positive", "clean"):
        result[key] = sum(bool(x[key]) for x in items)
        result["page_" + key] = sum(len(x[key]) for x in items)
    for arm in ARMS:
        result[arm] = {
            "visible": sum(bool(x[arm]) for x in items),
            "gain": sum(bool(x[arm]) and not x["A"] for x in items),
            "loss": sum(bool(x["A"]) and not x[arm] for x in items),
            "page_visible": sum(len(x[arm]) for x in items),
            "page_gain": sum(len(set(x[arm]) - set(x["A"])) for x in items),
            "page_loss": sum(len(set(x["A"]) - set(x[arm])) for x in items),
            "page_clipped": sum(len(set(x["clean"]) - set(x[arm])) for x in items),
        }
    return result


def _layer(records, targets, details, stage):
    others = []
    count = 0
    for k, record in records.items():
        pages = [
            page
            for page in record["pages"]
            if stage == "full" or page["turn"] <= record["cut"]
        ]
        count += len(pages)
        target = targets[k]
        if target is not None:
            details[k][stage] = _service(pages, target)
        services = {row[0] for page in pages for row in page["rows"]}
        others.extend(_service(pages, s) for s in services if s != target)

    targets_here = [x[stage] for x in details.values()]
    states = Counter(x["state"] for x in targets_here)
    return {
        "reports": len(records),
        "pages": count,
        "states": {state: states[state] for state in STATES},
        "target": _summary(targets_here),
        "other": _summary(others),
        **{
            status: _summary(
                [x[stage] for x in details.values() if x["initial"] == status]
            )
            for status in ("selected", "omitted", "invalid")
        },
    }


def evaluate(records, targets, initial):
    """An empty suspicion list omits the target. Invalid registrations do not qualify."""
    if not records.keys() == targets.keys() == initial.keys():
        raise ValueError("different report sets")
    details = {}
    for k in sorted(records):
        target = targets[k]
        if target is None:
            continue
        status = (
            "invalid"
            if initial[k] is None
            else "selected"
            if target in initial[k]
            else "omitted"
        )
        details[k] = {"service": target, "cut": records[k]["cut"], "initial": status}
    early = _layer(records, targets, details, "early")
    full = _layer(records, targets, details, "full")
    recovered = [
        k
        for k, x in details.items()
        if x["initial"] == "omitted"
        and x["early"]["state"] == "clipped"
        and x["early"]["C"]
    ]
    questions = sorted({k.rsplit("-r", 1)[0] for k in recovered})
    safe = not any(layer["target"]["C"]["loss"] for layer in (early, full))
    return {
        "early": early,
        "full": full,
        "details": details,
        "recovered": recovered,
        "recovered_questions": questions,
        "advance": len(questions) >= 2 and safe,
    }
