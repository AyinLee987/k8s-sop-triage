"""Print diagnostic LogQL only. The installed slow-request alert remains unchanged."""

from __future__ import annotations

import argparse
import json

from . import check

_STREAM = '{namespace="boutique", app="frontend", container="server"}'
_SLOW = "| http_resp_took_ms >= 180"
_END = '| __error__="" [2m]'
_CART = '| http_req_method="POST" | http_req_path="/cart"'
_THREE = '| http_resp_took_ms =~ "[1-9][0-9]{2}"'


def _split(expr):
    """Reuse the shared denominator only if the shipped ratio has its expected shape."""
    text = " ".join(line.strip() for line in expr.splitlines() if line.strip())
    head, slash, tail = text.partition(" / ")
    denominator = tail.removesuffix(" > 0.05")
    if (
        not slash
        or tail == denominator
        or not denominator.startswith("sum( count_over_time( " + _STREAM)
        or not denominator.endswith(_END + " ) )")
        or denominator.count(_STREAM) != 1
        or denominator.count(_END) != 1
        or _SLOW in denominator
        or head != denominator.replace(_END, _SLOW + " " + _END)
    ):
        raise ValueError("unexpected BoutiqueSlowRequests expression")
    return head, denominator


def expressions(scope):
    """Use only the source stream label. Unlabelled data never becomes a Pod via JSON."""
    if scope not in ("alert", "cart"):
        raise ValueError("unknown diagnostic scope")
    _, base = _split(check.expressions()[check.SLOW])
    filters = {"total": "", "slow": _SLOW}
    if scope == "cart":
        filters.update(three=_THREE, three_slow=_THREE + " " + _SLOW)
    result = {}
    for missing in (False, True):
        selector = _STREAM[:-1] + (', pod=""}' if missing else ', pod!=""}')
        grouped = base.replace(_STREAM, selector)
        if not missing:
            grouped = grouped.replace("sum(", "sum by (pod) (", 1)
        keep = "namespace" if missing else "pod"
        for name, extra in filters.items():
            pipeline = " ".join(
                s
                for s in (
                    _CART if scope == "cart" else "",
                    extra,
                    '| __error__=""',
                    "| keep " + keep,
                    "[12m]" if scope == "cart" else "[2m]",
                )
                if s
            )
            result[("unassigned_" if missing else "") + name] = grouped.replace(_END, pipeline)
    # An absent numerator can mean zero only for a present denominator.
    total, slow = result["total"], result["slow"]
    result["ratio"] = f"(({slow}) or (0 * {total})) / ({total})"
    return result


def summarize(counts):
    """Join complete, successful instant counts at the caller's shared timestamp."""
    if counts.keys() not in ({"total", "slow"}, {"total", "slow", "three", "three_slow"}):
        raise ValueError("incomplete count set")
    total = counts["total"]
    for series in counts.values():
        if not series.keys() <= total.keys() or any(type(n) is not int or n <= 0 for n in series.values()):
            raise ValueError("invalid count or absent denominator")
    result = {}
    for key, n in total.items():
        row = {k: v.get(key, 0) for k, v in counts.items()}
        if row["slow"] > n:
            raise ValueError("more slow entries than valid entries")
        row["over_five_percent"] = 20 * row["slow"] > n
        if "three" in row:
            hits = row["three_slow"]
            if hits > min(row["three"], row["slow"]) or row["three"] + row["slow"] - hits > n:
                raise ValueError("inconsistent duration bands")
            row["three_over_five_percent"] = 20 * hits > n
        result[key] = row
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scope",
        choices=("alert", "cart"),
        default="alert",
        help="alert: all frontend, 2 minutes. cart: POST /cart only, 12 minutes.",
    )
    parser.add_argument("--query", help="Print one expression, e.g. total, slow, ratio, unassigned_total")
    args = parser.parse_args()
    queries = expressions(args.scope)
    if args.query is None:
        print(json.dumps(queries, indent=2))
    elif args.query in queries:
        print(queries[args.query])
    else:
        parser.error("choose from " + ", ".join(queries))


if __name__ == "__main__":
    main()
