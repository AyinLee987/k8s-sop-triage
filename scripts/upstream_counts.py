"""R343. Count pre-submission service mentions, without inferring attribution."""

from collections import Counter

PRIMARY = "被拖累的上游"
CHANNELS = ("log", "body", "alias", "todo")


def _case(name):
    return name.rsplit("-r", 1)[0]


def _rounds(record, service):
    channels = record["channels"]
    result = {k: sorted(set(channels[k].get(service, ()))) for k in CHANNELS}
    result["text"] = sorted(set(result["body"]) | set(result["alias"]))
    return result


def _sizes(pairs):
    return {
        "pairs": len(pairs),
        "reports": len({name for name, _ in pairs}),
        "cases": len({_case(name) for name, _ in pairs}),
        "services": len({service for _, service in pairs}),
    }


def _summary(pairs, records):
    hits = {"all": pairs}
    for channel in CHANNELS:
        hits[channel] = {
            (name, service)
            for name, service in pairs
            if records[name]["channels"][channel].get(service)
        }
    hits["text"] = hits["body"] | hits["alias"]
    hits["with_todo"] = hits["text"] | hits["todo"]
    hits["todo_extra"] = hits["todo"] - hits["text"]
    hits["any"] = hits["with_todo"] | hits["log"]
    hits["none"] = pairs - hits["any"]
    result = {k: _sizes(v) for k, v in hits.items()}
    # A new report-service pair need not introduce a new report or fault case.
    result["todo_added"] = {
        k: result["with_todo"][k] - count for k, count in result["text"].items()
    }
    return result


def evaluate(records, labels):
    """Use distinct (report, service) pairs for all three comparison populations."""
    if records.keys() != labels.keys():
        raise ValueError("different report sets")
    passed = set()
    correct = set()
    main = set()
    extras = Counter()
    unmapped = 0
    for name, label in labels.items():
        if label["pass"]:
            passed.add(name)
        correct.update((name, service) for service in label["correct"] if service)
        for extra in label["extras"]:
            extras[extra["kind"]] += 1
            if extra["kind"] != PRIMARY:
                continue
            if extra["service"]:
                main.add((name, extra["service"]))
            else:
                unmapped += 1

    peers = set()
    details = []
    for name, service in sorted(main):
        cohort = sorted(p for p in passed if p != name and _case(p) == _case(name))
        peers.update((p, service) for p in cohort)
        details.append(
            {
                "name": name,
                "case": _case(name),
                "service": service,
                "last": records[name]["last"],
                **_rounds(records[name], service),
                "peers": {p: _rounds(records[p], service) for p in cohort},
            }
        )

    main_counts = _summary(main, records)
    return {
        "reports": {
            "n": len(records),
            "cases": len({_case(name) for name in records}),
            "passed": len(passed),
            "no_spoken": sum(not x["spoken"] for x in records.values()),
            "no_todos": sum(not x["todos"] for x in records.values()),
            "no_text": sum(
                not x["spoken"] and not x["todos"] for x in records.values()
            ),
        },
        "extras": dict(sorted(extras.items())),
        "unmapped": unmapped,
        "main": main_counts,
        "peers": _summary(peers, records),
        "correct": _summary(correct, records),
        "details": details,
        "advance": main_counts["text"]["cases"] >= 2,
    }
