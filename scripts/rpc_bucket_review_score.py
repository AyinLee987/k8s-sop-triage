"""R181 review. Detection, verbatim support, and an independently checked rationale."""

from pathlib import Path

from scripts import rpc_bucket_review as v

h, require = v.h, v.require
FILE = Path(__file__).resolve().parents[1] / "docs/RPC_BUCKET_REVIEWS.json"
POSITIVES = {("06", 3), ("13", 3), ("16", 2)}


def export(results, arm, verified):
    """Verified is a manual assessment of quote relevance and numerical explanation."""
    require(len(results) == 60 and verified <= POSITIVES)
    reviews = {}
    for key, item in zip(v.jobs(arm), results, strict=True):
        reviews[key] = [
            item["error"],
            item["linked"],
            item["change"],
            key in verified,
            item["cost"],
        ]
    rows = [[reviews[(slot, j)] for j in (1, 2, 3)] for slot in v.t.design()]
    validate(rows)
    return rows


def validate(rows):
    require(type(rows) is list and len(rows) == 20)
    for slot, sequence in zip(v.t.design(), rows, strict=True):
        require(type(sequence) is list and len(sequence) == 3)
        for j, item in enumerate(sequence, 1):
            require(type(item) is list and len(item) == 5)
            error, linked, _change, verified, cost = item
            require(all(type(x) is bool for x in item[:4]))
            require(not linked or error)
            require(not verified or (linked and (slot, j) in POSITIVES))
            require(type(cost) is list and len(cost) == 3)
            require(all(type(k) is int and k >= 0 for k in cost) and cost[1] <= cost[0])


def score(rows):
    validate(rows)
    positives = other = first = exact = risk = valid = 0
    cost = [0, 0, 0]
    for slot, sequence in zip(v.t.design(), rows, strict=True):
        seen = False
        for j, (error, linked, change, verified, usage) in enumerate(sequence, 1):
            is_target = (slot, j) in POSITIVES
            cost = [a + b for a, b in zip(cost, usage, strict=True)]
            risk += change
            if not error:
                continue
            positives += is_target
            other += not is_target
            valid += linked
            first += is_target and not seen
            exact += verified and not seen and not change
            seen = True
    return {
        "target_flags": positives,
        "other_flags": other,
        "unique_quotes": valid,
        "first_step": first,
        "strict": exact,
        "change": risk,
        "cost": cost,
    }


def stop(report):
    return (
        report["strict"] == len(POSITIVES)
        and report["other_flags"] == report["change"] == 0
    )


def summarize(data):
    require(type(data) is dict and "direct" in data and set(data) <= set(v.ARMS))
    table = {arm: score(rows) for arm, rows in data.items()}
    require(stop(table["direct"]) == ("bins" not in data))
    return table


if __name__ == "__main__":
    print(h.encode(summarize(h.get(FILE))))
