"""Verify the arithmetic of a specific claim in R167 at the precision of its source."""

from __future__ import annotations

from decimal import Decimal
from statistics import median

from scripts import checkout_receiver_outcomes as score

h = score.h
require = score.require
QUOTES = ("全程中位数726.23毫秒", "全程中位数比甲高211.49毫秒")


def stats(text):
    """Use only the two-decimal observations the agent was shown."""
    prefix = score.hand.INTRO + "\n"
    require(text.startswith(prefix))
    lines = text[len(prefix) :].splitlines()
    require(len(lines) == 2)
    sides = []
    for name, line in zip("甲乙", lines, strict=True):
        label = name + "路全程 "
        require(line.startswith(label) and "。到支付通过" in line)
        raw = line[len(label) :].split("。到支付通过", 1)[0].split("、")
        values = sorted(Decimal(s) for s in raw)
        require(
            len(values) == 12
            and all(
                t.is_finite() and t > 0 and t.as_tuple().exponent == -2 for t in values
            )
        )
        sides.append(values)
    a, b = sides
    return {
        "centers": [a[5:7], b[5:7]],
        "medians": [median(a), median(b)],
        "difference": median(b) - median(a),
        "left_pair": median(a[4:6]),
    }


def example(items):
    """Retrospective audit of two observed strings. No free-text classification."""
    candidates = [
        (k, v) for k, v in items.items() if all(q in v["text"] for q in QUOTES)
    ]
    require(len(candidates) == 1)
    key, entry = candidates[0]
    text = entry["text"]
    require(all(text.count(q) == 1 for q in QUOTES))
    numbers = stats(entry["data"])
    a, b = numbers["medians"]
    reported = Decimal("726.23")
    gap = Decimal("211.49")
    require(a != reported and numbers["difference"] != gap and b - reported == gap)
    offsets = [text.index(q) for q in QUOTES]
    require(offsets[0] < offsets[1])
    return {
        "draft": key,
        "offsets": offsets,
        "centers": [list(map(str, pair)) for pair in numbers["centers"]],
        "medians": [str(a), str(b)],
        "difference": str(numbers["difference"]),
        "reported": [str(reported), str(gap)],
        "consistent_with_left_pair": reported == numbers["left_pair"],
    }


def audit(data, measurements):
    windows = score.hand.source(measurements)
    drafts = score.hand.prefix(windows, data["records"], "drafts")
    require(h.digest(drafts) == data["votes"]["drafts"]["prefix"])
    issue = example(drafts["items"])
    _, plan = score.hand.design()
    detail = {}
    for key, (earlier, arm) in plan.items():
        if earlier != issue["draft"]:
            continue
        out = data["records"]["branches"][key]["response"]
        detail[arm] = {
            "key": key,
            "literal_mentions": [
                [v in text for v in issue["reported"]]
                for text in [*out["notes"], out["final"]]
            ],
            "quoted_draft": [
                r["x"] for r in out["checks"] if r["i"] == 1 and r["anchored"]
            ],
        }
    require(set(detail) == set("ABC"))
    return {**issue, "continuations": detail}


if __name__ == "__main__":
    print(
        h.encode(
            audit(h.get(score.FILE), score.hand.obs.timing.read(score.hand.obs.FILE))
        )
    )
