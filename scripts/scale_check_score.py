"""R404. Compare displayed leaders, top-20 coverage and the original latency column."""

from scripts.rank_units_result import read
from scripts.source_disagreement import summarize

WINDOWS = ("60", "180", "600")
ARMS = ("base", "shift", "drop", "floor")
EXAMPLES = ("q015", "q060")
LATENCY = "emailservice_latency"


def _view(board):
    rows = [{"name": name, "score": value} for name, value in board]
    names = read(rows)["names"]
    ranked = [(read([row])["service"], row["score"]) for row in rows]
    pick = summarize(ranked)["pick"] if ranked else None
    rank = names.index(LATENCY) + 1 if LATENCY in names else None
    return pick, {service for service, _ in ranked}, rank


def _delta(before, after, keys):
    return {
        "hit": len(after & keys),
        "gain": sorted((after - before) & keys),
        "loss": sorted((before - after) & keys),
        "net": len(after & keys) - len(before & keys),
    }


def _window(items, truth, w):
    keys = set(items)
    views = {arm: {k: _view(items[k][w]["boards"][arm]) for k in keys} for arm in ARMS}
    top = {
        arm: {k for k in keys if rows[k][0] == truth[k]} for arm, rows in views.items()
    }
    covered = {
        arm: {k for k in keys if truth[k] in rows[k][1]} for arm, rows in views.items()
    }

    def summary(arm, subset):
        return {
            "n": len(subset),
            "top": _delta(top["base"], top[arm], subset),
            "coverage": _delta(covered["base"], covered[arm], subset),
        }

    return {
        arm: {
            **summary(arm, keys),
            "changed": sorted(k for k in keys if rows[k][0] != views["base"][k][0]),
            "missing": sorted(k for k in keys if rows[k][0] is None),
            "without_two": summary(arm, keys.difference(EXAMPLES)),
            "email_rank": {k: rows[k][2] for k in EXAMPLES if k in keys},
        }
        for arm, rows in views.items()
    }


def score(items, labels):
    """Keep abstentions in the denominator. Only the 180-second floor gates follow-up."""
    if items.keys() != labels.keys() or any(
        not row["service"] for row in labels.values()
    ):
        raise ValueError("missing or mismatched service labels")
    truth = {k: row["service"] for k, row in labels.items()}
    windows = {w: _window(items, truth, w) for w in WINDOWS}
    main = windows["180"]["floor"]
    gate = {
        "no_loss": not main["top"]["loss"],
        "new_gain": main["without_two"]["top"]["net"] > 0,
        "kept_q060": main["email_rank"].get("q060") is not None,
    }
    return {"windows": windows, "gate": gate, "passed": all(gate.values())}
