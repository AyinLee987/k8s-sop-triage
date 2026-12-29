"""Match independent arithmetic inventories to the previously frozen detectors."""

from __future__ import annotations

from scripts import checkout_median_check as calc
from scripts import checkout_resource_votes as vote

task = vote.task
h = vote.h
require = vote.require
FILE = vote.FILE.with_name("CHECKOUT_MEDIAN_READERS.json")


def blind(measurements, data):
    entries = task.tasks(measurements)
    packet = task.review(entries, data["records"])
    vote.verify(packet, data["votes"])
    return packet["items"]


def sources(items):
    data = {}
    prefix = task.INTRO + "\n"
    for k, v in items.items():
        require(v["given"].startswith(prefix))
        given = v["given"][len(prefix) :].split("\n同窗补到的存活检查。", 1)
        require(len(given) == 2 and given[1])
        data[k] = given[0], v["text"]
    return data


def inventory(pairs, observations):
    """One row per numeric mention. Positional keys disambiguate equal values."""
    exact = {}
    excluded = []
    for item in observations:
        require(type(item) is list and len(item) == 5)
        k, offset, value, subject, category = item
        require(k in pairs and type(offset) is int and offset >= 0)
        body = pairs[k][1]
        require(
            type(value) is str
            and bool(value.strip())
            and body[offset:].startswith(value)
        )
        require(category in ("exact", "approx", "unclear"))
        require(subject in ("甲", "乙", "甲乙", "乙甲", "?"))
        if category != "exact":
            excluded.append(item)
            continue
        require(subject != "?" and (k, offset) not in exact)
        exact[k, offset] = {"subject": subject, "at": offset, "value": value}
    return exact, excluded


def evaluate(items, labels):
    pairs = sources(items)
    texts = {k: text for k, (_, text) in pairs.items()}
    require(labels.keys() == {"texts", "readers", "final", "notes"})
    require(h.digest(texts) == labels["texts"])
    require(len(labels["readers"]) == 2)
    a, b, final = [inventory(pairs, v) for v in [*labels["readers"], labels["final"]]]
    if a != b or b != final:
        require(type(labels["notes"]) is str and labels["notes"].strip())
    gold, skip = final
    claims = {}
    truth = {}
    mentions = 0
    for k, (info, text) in pairs.items():
        outcome = calc.inspect(info, text)
        mentions += outcome["labels"]
        claims.update({(k, r["at"]): r for r in outcome["claims"]})
        applicable = sorted(
            (r for (name, _), r in gold.items() if name == k), key=lambda r: r["at"]
        )
        for r in calc.check(calc.inputs(info), applicable):
            truth[k, r["at"]] = r
    matched = {
        key
        for key, v in claims.items()
        if key in truth
        and (v["subject"], v["value"]) == (truth[key]["subject"], truth[key]["value"])
    }
    actual = {key for key, r in truth.items() if r["flag"]}

    def report(alerts):
        correct = alerts & matched & actual
        return {
            "alerts": sorted(alerts),
            "correct": sorted(correct),
            "false": sorted(alerts - correct),
            "missed": sorted(actual - correct),
        }

    return {
        "reports": len(items),
        "mention_count": mentions,
        "exact": len(gold),
        "skipped": skip,
        "inventory_sizes": [len(a[0]), len(b[0])],
        "matched": len(matched),
        "missed_spans": sorted(truth.keys() - matched),
        "extra_spans": sorted(claims.keys() - matched),
        "literal": report({k for k, v in claims.items() if not v["literal"]}),
        "recomputed": report({k for k, v in claims.items() if v["flag"]}),
        "first_errors": {
            k: min(pos for name, pos in actual if name == k)
            for k in sorted({q[0] for q in actual})
        },
        "conflicts": [[k, r] for k, r in claims.items() if r["flag"]],
    }


if __name__ == "__main__":
    read = task.study.replica.timing.read
    packet = blind(read(task.study.FILE), read(vote.FILE))
    print(h.encode(evaluate(packet, read(FILE))))
