"""R335. Score endpoint advice and hypothetical withdrawals on one ticket stratum."""

from collections import Counter
from fractions import Fraction

ARMS = ("A1", "B1", "A2", "B2")
VETOES = ("all", "exists", "any", "same", "low", "high")
METHODS = ("keep", "none", *VETOES, "random")
OPPORTUNITIES = ("outside", "absent", "stable_only", "other")
ADVICE = ("removed_wrong", "lost_correct", "kept_correct", "kept_wrong")
SEND = (
    "n",
    "original_hits",
    "hits",
    "gain",
    "loss",
    "restored",
    "forgone",
    "still_wrong",
    "unchanged",
    "withdrawn",
)


def _validate(pred, truth, rows):
    if pred.keys() != truth.keys() or (rows is not None and pred.keys() != rows.keys()):
        raise ValueError("ticket sets differ")
    for key, item in pred.items():
        advice, pool, flags = item["service"], item["pool"], item["veto"]
        if not isinstance(truth[key], str) or not truth[key].strip():
            raise ValueError("missing target")
        if advice is not None and (not isinstance(advice, str) or not advice.strip()):
            raise ValueError("invalid suggested service")
        if (
            type(pool) is not bool
            or (pool and advice is None)
            or item["opportunity"] not in OPPORTUNITIES
            or pool != (item["opportunity"] != "outside")
            or flags.keys() != set(VETOES)
            or any(type(v) is not bool for v in flags.values())
            or flags["all"] != pool
            or (not pool and any(flags.values()))
        ):
            raise ValueError("invalid withdrawal pool or flags")
        if rows is None:
            continue
        if rows[key].keys() != {"first", *ARMS}:
            raise ValueError("incomplete handoff group")
        for row in rows[key].values():
            if (
                row["dispatch"] not in ("send", "hold")
                or not isinstance(row["service"], str)
                or not row["service"].strip()
            ):
                raise ValueError("invalid handoff")


def _send(original, target, advice, withdraw):
    """Separate remaining overwrites vs original from withdrawals vs full adoption."""
    final = original if withdraw or advice is None else advice
    return {
        "n": True,
        "original_hits": original == target,
        "hits": final == target,
        "gain": original != target == final,
        "loss": original == target != final,
        "restored": withdraw and original == target != advice,
        "forgone": withdraw and original != target == advice,
        "still_wrong": withdraw and len({original, target, advice}) == 3,
        "unchanged": withdraw and original == advice,
        "withdrawn": withdraw,
    }


def _count_sends(totals, sends, target, advice, withdraw, weight):
    # One decision per ticket applies to all four arms, including the random control.
    seen = set()
    for arm, original in sends.items():
        flags = _send(original, target, advice, withdraw)
        for key, active in flags.items():
            if active:
                totals[arm][key] += weight
                totals["total"][key] += weight
                seen.add(key)
    for key in seen:
        totals["unique"][key] += weight


def _method(name, pred, truth, sent, share):
    counts = Counter()
    totals = {arm: Counter() for arm in (*ARMS, "total", "unique")}
    for key, item in pred.items():
        advice, target = item["service"], truth[key]
        if name == "random":
            chance = share if item["pool"] else 0
        elif name == "none":
            chance = int(advice is not None)
        elif name == "keep":
            chance = 0
        else:
            chance = int(item["veto"][name])
        for withdraw, weight in ((True, chance), (False, 1 - chance)):
            if not weight:
                continue
            if advice is not None:
                if withdraw:
                    label = "lost_correct" if advice == target else "removed_wrong"
                else:
                    label = "kept_correct" if advice == target else "kept_wrong"
                counts[label] += weight
            if sent is not None:
                _count_sends(totals, sent[key], target, advice, withdraw, weight)

    number = float if name == "random" else int
    result = {key: number(counts[key]) for key in ADVICE}
    result["withdrawn"] = number(counts["removed_wrong"] + counts["lost_correct"])
    result["send"] = None
    if sent is not None:
        result["send"] = {
            arm: {
                **{key: number(c[key]) for key in SEND},
                "net": number(c["restored"] - c["forgone"]),
            }
            for arm, c in totals.items()
        }
    return result


def score(pred, truth, rows=None):
    """Compare keeping all advice, rejecting all, six vetoes and a matched lottery.

    The lottery samples tickets without replacement within the supplied stratum.
    Each eligible ticket has inclusion probability same_count / pool_size.
    Deduplication precedes weighting and is separate for each outcome.
    """
    _validate(pred, truth, rows)
    opportunities = Counter(x["opportunity"] for x in pred.values())
    pool = sum(x["pool"] for x in pred.values())
    share = Fraction(sum(x["veto"]["same"] for x in pred.values()), pool) if pool else 0
    sent = None
    if rows is not None:
        sent = {
            key: {
                arm: group[arm]["service"]
                for arm in ARMS
                if group[arm]["dispatch"] == "send"
            }
            for key, group in rows.items()
        }
    return {
        "n": len(pred),
        "pool": pool,
        "opportunities": {k: opportunities[k] for k in OPPORTUNITIES},
        "methods": {name: _method(name, pred, truth, sent, share) for name in METHODS},
    }
