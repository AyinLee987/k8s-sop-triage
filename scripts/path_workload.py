"""R334. Compare actual dispatch checks and lotteries matched to the paired-path workload."""

from hashlib import sha256
from math import prod

from scripts import dispatch_policy as prior
from triage.redecision import require

ORIGINS = prior.SOURCES[1:]
SIGNALS = ("B", "P", "C")
RISKS = ("riskA", "riskB")
METHODS = ("none", "change", "checkout", "to_checkout", *SIGNALS, *RISKS)


def _validate(rows, truth, signals, risks):
    require(rows and rows.keys() == truth.keys() == signals.keys() == risks.keys())
    for k, group in rows.items():
        require(type(k) is str and type(truth[k]) is str and truth[k].strip())
        require(group.keys() == set(prior.SOURCES))
        for entry in group.values():
            require(type(entry.get("service")) is str and entry["service"].strip())
            require(entry.get("dispatch") in ("send", "hold"))
        require(signals[k].keys() == set(SIGNALS))
        for endpoints in signals[k].values():
            require(isinstance(endpoints, (set, frozenset)))
            require(all(type(v) is str and v.strip() for v in endpoints))
        require(risks[k].keys() == set(ORIGINS))
        for pair in risks[k].values():
            require(pair.keys() == set(prior.MODELS))
            require(all(type(v) is int and 0 <= v <= 200 for v in pair.values()))


def _weights(group, origin, endpoints, scores):
    service = group[origin]["service"]
    changed = service != group["first"]["service"]
    checkout = service == "checkoutservice"
    return {
        "none": 0,
        "change": int(changed),
        "checkout": int(checkout),
        "to_checkout": int(changed and checkout),
        **{m: int(service in endpoints[m]) for m in SIGNALS},
        **{"risk" + m: scores[m] for m in prior.MODELS},
    }


def _source(rows, truth, signals, risks, origin):
    sent = [k for k in rows if rows[k][origin]["dispatch"] == "send"]
    order = sorted(
        sent, key=lambda k: sha256(f"{prior.SEED}/{origin}/{k}".encode()).digest()
    )
    points = {k: _weights(rows[k], origin, signals[k], risks[k][origin]) for k in order}
    wrong = {k for k in order if rows[k][origin]["service"] != truth[k]}
    budget = (len(order) + 9) // 10
    c_budget = sum(p["C"] for p in points.values())
    methods, chances = {}, {}
    for method in METHODS:
        weights = {k: p[method] for k, p in points.items()}
        slots = budget if method in RISKS else sum(weights.values())
        # Natural alerts never fill unused places. The text risk queues retain
        # R333's fixed 10% size and its original per-source lottery order.
        actual, _ = prior._queue(order, weights, slots, wrong)
        methods[method] = {**actual, "unique": actual["caught"]}
        # At equal cost each boolean rule fills from its negatives if needed.
        # For a uniform tie only the marginal selection chances matter here.
        _, chances[method] = prior._queue(order, weights, c_budget, wrong)
    chances["random"] = chances["none"]
    return {
        "send": len(order),
        "budget": budget,
        "c_budget": c_budget,
        "wrong": len(wrong),
        "wrong_cases": sorted(wrong),
        "methods": methods,
    }, chances


def _matched(chances, origins):
    """Independent lotteries across sources. A correct sibling cannot cover a mistake."""
    out = {}
    for method in (*METHODS, "random"):
        draws = [chances[origin][method] for origin in origins]
        keys = sorted(set().union(*draws))
        out[method] = {
            "expected": float(sum(sum(draw.values()) for draw in draws)),
            "unique_expected": float(
                sum(1 - prod(1 - draw.get(k, 0) for draw in draws) for k in keys)
            ),
        }
    return out


def compare(rows, truth, signals, risks):
    """Count later sends by occurrence. Retain ticket identities for distinct coverage."""
    _validate(rows, truth, signals, risks)
    sources, chances = {}, {}
    for origin in ORIGINS:
        src, chances[origin] = _source(rows, truth, signals, risks, origin)
        src["matched"] = _matched(chances, (origin,))
        sources[origin] = src

    total = {
        key: sum(src[key] for src in sources.values())
        for key in ("send", "wrong", "budget", "c_budget")
    }
    total["wrong_cases"] = sorted(
        {k for src in sources.values() for k in src["wrong_cases"]}
    )
    methods = {}
    for name in METHODS:
        values = [src["methods"][name] for src in sources.values()]
        caught = sorted({k for value in values for k in value["caught_cases"]})
        methods[name] = {
            **{
                field: sum(v[field] for v in values)
                for field in ("reviewed", "caught", "delayed", "remaining")
            },
            "unique": len(caught),
            "caught_cases": caught,
        }
    total["methods"] = methods
    total["matched"] = _matched(chances, ORIGINS)
    return {"sources": sources, "total": total}
