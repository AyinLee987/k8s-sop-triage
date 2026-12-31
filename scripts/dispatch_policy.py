"""R333. Fixed review queues and source-independent boundary lotteries."""

from collections import Counter
from fractions import Fraction
from hashlib import sha256
from math import prod

SEED = 202612333
SOURCES = ("first", "A1", "B1", "A2", "B2")
RULES = ("word", "common", "rare")
MODELS = ("A", "B")


def _require(ok):
    if not ok:
        raise ValueError("invalid dispatch packet")


def _risk(pair):
    _require(len(pair) == 2)
    if all(type(v) is int and 0 <= v <= 100 for v in pair):
        return sum(pair)
    return -1


def _queue(order, weights, budget, wrong):
    # Stable sorting preserves the common per-source SHA lottery at each tie.
    selected = sorted(order, key=weights.get, reverse=True)[:budget] if budget else []
    chance = {}
    if selected:
        cutoff = weights[selected[-1]]
        counts = Counter(weights.values())
        slots = sum(weights[k] == cutoff for k in selected)
        share = Fraction(slots, counts[cutoff])
        for k in wrong:
            chance[k] = share if weights[k] == cutoff else int(weights[k] > cutoff)
    caught = sorted(wrong.intersection(selected))
    return {
        "selected": selected,
        "reviewed": len(selected),
        "caught": len(caught),
        "caught_cases": caught,
        "delayed": len(selected) - len(caught),
        "remaining": len(wrong) - len(caught),
        "tie_expected": float(sum(chance.values())),
    }, chance


def _source(rows, truth, votes, origin):
    sent = {k: r[origin] for k, r in rows.items() if r[origin]["dispatch"] == "send"}
    budget = (len(sent) + 9) // 10
    order = sorted(sent, key=lambda k: sha256(f"{SEED}/{origin}/{k}".encode()).digest())
    freq = Counter(r["service"] for r in sent.values())
    common = {k: freq[r["service"]] for k, r in sent.items()}
    weights = {
        "none": {},
        "random": dict.fromkeys(sent, 0),
        "word": {k: int(r["word"]) for k, r in sent.items()},
        "common": common,
        "rare": {k: -v for k, v in common.items()},
    }
    if votes is not None:
        for model in MODELS:
            weights[model] = {k: _risk(votes[k, origin][model]) for k in sent}
    wrong = {k for k, r in sent.items() if r["service"] != truth[k]["service"]}
    methods, chances = {}, {}
    for name, scores in weights.items():
        methods[name], chances[name] = _queue(
            order, scores, 0 if name == "none" else budget, wrong
        )
    return {
        "send": len(sent),
        "budget": budget,
        "wrong": len(wrong),
        "wrong_cases": sorted(wrong),
        "methods": methods,
    }, chances


def _stage(sources, chances, origins):
    """Only a selected wrong occurrence counts when a ticket recurs."""
    wrong = sorted({k for r in origins for k in sources[r]["wrong_cases"]})
    methods = {}
    for name in chances[origins[0]]:
        caught = {
            k for r in origins for k in sources[r]["methods"][name]["caught_cases"]
        }
        expected = sum(
            1 - prod(1 - chances[r][name].get(k, 0) for r in origins) for k in wrong
        )
        methods[name] = {
            "caught": len(caught),
            "caught_cases": sorted(caught),
            "tie_expected": float(expected),
        }
    return {"wrong": len(wrong), "wrong_cases": wrong, "methods": methods}


def score(rows, truth, *, votes=None):
    """Use tie_expected under random for the uniform baseline, not its sampled count."""
    _require(rows and rows.keys() == truth.keys())
    if votes is not None:
        _require(votes.keys() == {(k, r) for k in rows for r in SOURCES})
        _require(all(v.keys() == set(MODELS) for v in votes.values()))
    for k, entries in rows.items():
        _require(entries.keys() == set(SOURCES) and truth[k]["service"])
        for entry in entries.values():
            _require(type(entry["service"]) is str and entry["service"].strip())
            _require(
                entry["dispatch"] in ("send", "hold") and type(entry["word"]) is bool
            )
    sources, chances = {}, {}
    for r in SOURCES:
        sources[r], chances[r] = _source(rows, truth, votes, r)
    stages = {
        "first": _stage(sources, chances, SOURCES[:1]),
        "later": _stage(sources, chances, SOURCES[1:]),
    }
    pools = [stage["methods"] for stage in stages.values()]
    totals = {m: sum(pool[m]["caught"] for pool in pools) for m in pools[0]}
    skip = any(
        all(src["methods"][m]["remaining"] == 0 for src in sources.values())
        for m in RULES
    )
    gate = None
    if votes is not None:
        gate = {
            "ahead": totals["B"] >= 1 + max(totals[m] for m in ("A", *RULES)),
            "not_below_A": all(p["B"]["caught"] >= p["A"]["caught"] for p in pools),
            "above_random": all(
                p["B"]["caught"] > p["random"]["tie_expected"] for p in pools
            ),
        }
    return {
        "sources": sources,
        "stages": stages,
        "totals": totals,
        "skip_models": skip,
        "gate": gate,
        "advance": gate is not None and all(gate.values()),
    }
