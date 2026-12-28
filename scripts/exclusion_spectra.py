"""Rank previously excluded services by assumed route coverage, without reading logs."""

from fractions import Fraction

# One route mask per distinct operation shape. ListProducts combines the direct
# H call and nested PCO calls. Repeated calls on a request count only once.
_OPERATIONS = {
    "frontend": ("HPCO",),
    "cartservice": ("HPCO", "O"),
    "redis-cart": ("HPCO", "O"),
    "currencyservice": ("HPCO",),
    "productcatalogservice": ("HPCO", "PCO"),
    "recommendationservice": ("PCO",),
    "adservice": ("HP",),
    "shippingservice": ("CO", "O"),
    "checkoutservice": ("O",),
    "paymentservice": ("O",),
    "emailservice": ("O",),
}
SERVICES = frozenset(_OPERATIONS)
_METHODS = frozenset(("all", "slow_only", "service", "operation", "reduced"))
_ROUTES = frozenset("HPCO")
Counts = dict[str, tuple[int, int]]
Mask = frozenset[str]


def _validate(counts: Counts, candidates: tuple[str, ...], method: str) -> None:
    if (
        type(counts) is not dict
        or any(type(route) is not str for route in counts)
        or counts.keys() != _ROUTES
    ):
        raise ValueError("counts must contain exactly H, P, C and O")
    for pair in counts.values():
        if (
            type(pair) is not tuple
            or len(pair) != 2
            or any(type(n) is not int or n < 0 for n in pair)
        ):
            raise ValueError("each route needs a pair of nonnegative integer counts")
    if (
        type(candidates) is not tuple
        or any(type(name) is not str or name not in SERVICES for name in candidates)
        or len(set(candidates)) != len(candidates)
    ):
        raise ValueError("candidates must be a tuple of distinct known service names")
    if type(method) is not str or method not in _METHODS:
        raise ValueError("unknown method")


def _patterns(name: str, active: Mask, method: str) -> frozenset[Mask]:
    operations = _OPERATIONS[name]
    if method == "reduced" and name == "productcatalogservice":
        operations = ("H", "P")
    if method in ("service", "slow_only"):
        operations = ("".join(operations),)
    # Projection can erase operations or make distinct masks equivalent.
    return frozenset(
        active.intersection(code) for code in operations if not active.isdisjoint(code)
    )


def rank(
    counts: Counts, candidates: tuple[str, ...], method: str
) -> tuple[tuple[str, ...], str]:
    """Return the sorted top set and reason, retaining every candidate on abstention."""
    _validate(counts, candidates, method)
    names = tuple(sorted(candidates))
    if method == "all":
        return names, "baseline"
    if len(names) < 2:
        return names, "shortlist"
    active = frozenset(route for route, pair in counts.items() if any(pair))
    if len(active) < 2:
        return names, "routes"
    total_slow = sum(slow for _, slow in counts.values())
    if not total_slow or not any(fast for fast, _ in counts.values()):
        return names, "contrast"
    patterns = {name: _patterns(name, active, method) for name in names}
    if not all(patterns.values()):
        return names, "unseen"
    if len(set(patterns.values())) == 1:
        return names, "same"

    def score(mask: Mask) -> Fraction:
        fast = sum(counts[route][0] for route in mask)
        slow = sum(counts[route][1] for route in mask)
        if method == "slow_only":
            return Fraction(int(slow > 0 and fast == 0))
        return Fraction(slow**2, total_slow * (fast + slow))

    scores = {name: max(map(score, masks)) for name, masks in patterns.items()}
    best = max(scores.values())
    if not best:
        return names, "empty"
    picks = tuple(name for name in names if scores[name] == best)
    return (names, "tie") if picks == names else (picks, "ranked")
