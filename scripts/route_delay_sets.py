"""What can exact GET latency deltas tell us about catalog client time?

Only the witness generator sees causes. The solver takes nonnegative durations
and projections of a fixed v0.10.3 serial, successful-path model. The units
are arbitrary. This is a finite pressure test, not a classifier for live spans.
"""

from __future__ import annotations

import argparse
import csv
import sys
from functools import cache
from itertools import combinations
from pathlib import Path

# Rows are H, P, C0 and C1. Recommendation returns five identifiers but the
# final slice displays four. Local costs here are outside client RPC timers.
COUNTS = {
    "get_cart": (1, 1, 1, 1),
    "recommend_self": (0, 1, 1, 1),
    "ad": (1, 1, 0, 0),
    "quote": (0, 0, 1, 1),
    "currencies": (1, 1, 1, 1),
    "convert": (9, 1, 1, 2),
    "list_direct": (1, 0, 0, 0),
    "list_nested": (0, 1, 1, 1),
    "detail": (0, 6, 5, 6),
    "page": (1, 1, 1, 1),
    "after_detail": (0, 6, 5, 6),
    "visible_items": (9, 5, 4, 5),
    "cart_lines": (0, 0, 0, 1),
}
CATALOG = ("detail", "list_direct", "list_nested")
BUNDLES = {
    "currency": ("currencies", "convert"),
    "catalog": CATALOG,
    "direct_catalog": ("detail", "list_direct"),
    "list_all": ("list_direct", "list_nested"),
}
SERVICE = ("get_cart", "recommend_self", "ad", "quote", "currency", "catalog")
METHOD = SERVICE + (
    "direct_catalog",
    "detail",
    "list_direct",
    "list_nested",
    "list_all",
    "currencies",
    "convert",
)
FULL = METHOD + ("page", "after_detail", "visible_items", "cart_lines")
LAYERS = {"service": SERVICE, "method": METHOD, "full": FULL}
ROUTES = (0, 1, 2, 3)
VIEWS = {
    "carts": (2, 3),
    "routes": ROUTES,
    "details": (*ROUTES, 4),
    "recommend": (*ROUTES, 5),
    "both": (*ROUTES, 4, 5),
    "catalog_timers": (*ROUTES, 4, 6, 7),
}
SHEET = Path(__file__).resolve().parents[1] / "docs" / "ROUTE_DELAY_SETS.csv"


def add(*vectors):
    return tuple(map(sum, zip(*vectors, strict=True)))


def functions(name):
    return BUNDLES.get(name, (name,))


def catalog(name):
    return bool(set(CATALOG).intersection(functions(name)))


def profile(name):
    """The last four readings are P details, P outer rec, H list, P nested list."""
    methods = functions(name)
    totals = add(*(COUNTS[key] for key in methods))

    def contribution(row, *keys):
        return sum(COUNTS[key][row] for key in keys if key in methods)

    return (
        *totals,
        contribution(1, "detail"),
        contribution(1, "recommend_self", "list_nested"),
        contribution(0, "list_direct"),
        contribution(1, "list_nested"),
    )


def cases():
    yield "steady", (0,) * 8, False
    for name in FULL:
        yield name, profile(name), catalog(name)
    for a, b in combinations(FULL, 2):
        for i, j in ((1, 1), (2, 1), (1, 2)):
            delay = add(*([profile(a)] * i + [profile(b)] * j))
            yield f"{i}*{a}+{j}*{b}", delay, catalog(a) or catalog(b)


def on_ray(y, u):
    """Strictly positive multiplier. Invisible effects can explain a zero row."""
    if not any(u):
        return not any(y)
    k = next(i for i, v in enumerate(u) if v)
    return y[k] > 0 and all(p * u[k] == q * y[k] for p, q in zip(y, u, strict=True))


def fits(y, u, v):
    """Two active sources. Cramer's rule in a non-singular projection, then
    verify every coordinate. There is no floating point tolerance or weight grid.
    """
    if not any(u):
        return on_ray(y, v)
    if not any(v):
        return on_ray(y, u)
    i = next(k for k, value in enumerate(u) if value)
    for j in range(len(y)):
        det = u[i] * v[j] - u[j] * v[i]
        if det:
            a = y[i] * v[j] - y[j] * v[i]
            b = u[i] * y[j] - u[j] * y[i]
            return (
                a * det > 0
                and b * det > 0
                and all(
                    a * p + b * q == r * det for p, q, r in zip(u, v, y, strict=True)
                )
            )
    # The two nonzero nonnegative profiles are proportional.
    return on_ray(y, u)


def project(vector, view):
    return tuple(vector[x] for x in VIEWS[view])


@cache
def profiles(layer, view):
    return tuple(
        (name, project(profile(name), view), catalog(name)) for name in LAYERS[layer]
    )


def explanations(y, layer, view):
    if len(y) != len(VIEWS[view]) or any(type(x) is not int or x < 0 for x in y):
        raise ValueError("expected complete nonnegative integer increments")
    if not any(y):
        yield (), False
    options = profiles(layer, view)
    for name, u, target in options:
        if on_ray(y, u):
            yield (name,), target
    for (a, u, ca), (b, v, cb) in combinations(options, 2):
        if fits(y, u, v):
            yield (a, b), ca or cb


@cache
def decide(y, layer, view):
    votes = {flag for _, flag in explanations(y, layer, view)}
    if not votes:
        return "incompatible"
    if len(votes) > 1:
        return "mixed"
    return "yes" if True in votes else "no"


def summary(layer, view):
    groups = {}
    counts = dict.fromkeys(("yes", "no", "mixed", "incompatible", "wrong", "unsafe"), 0)
    for _, delay, truth in cases():
        y = project(delay, view)
        selected = decide(y, layer, view)
        groups[y] = selected
        counts[selected] += 1
        if selected in ("no", "yes"):
            counts["wrong"] += int((selected == "yes") != truth)
            counts["unsafe"] += int(decide(y, "full", view) != selected)
    return {
        "layer": layer,
        "view": view,
        **counts,
        "observations": len(groups),
        **{
            f"obs_{tag}": list(groups.values()).count(tag)
            for tag in ("yes", "no", "mixed", "incompatible")
        },
    }


def report():
    return [
        summary(layer, view)
        for layer in LAYERS
        for view in VIEWS
        if layer == "full" or view in ("carts", "routes")
    ]


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--verify", action="store_true")
    args = cli.parse_args()
    rows = report()
    if args.verify:
        with SHEET.open(encoding="utf-8", newline="") as f:
            if list(csv.DictReader(f)) != [
                {k: str(v) for k, v in r.items()} for r in rows
            ]:
                raise ValueError("published stress table changed")
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
