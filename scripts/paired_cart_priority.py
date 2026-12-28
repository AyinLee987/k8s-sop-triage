"""Which client RPC to time first? Compare compact visits with unpaired totals."""

import argparse
import json
import re
from fractions import Fraction
from pathlib import Path
from statistics import median

from scripts import (
    add_request_review as prior,
)
from scripts import (
    exclusion_routes as base,
)
from scripts import (
    route_contrast,
)
from triage import catalog_scope, holmes_io, trajectory
from triage import redirect_history as redirects
from triage.frontend_failures import visible_log_pages
from triage.log_pages import reviewed_events, validated_pages
from triage.request_sample import page_completions

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "PAIRED_CART_PRIORITY.json"


def marker(lines, pod, seq):
    """Read the in-request add marker, not the preceding/following display."""

    def row(n):
        return holmes_io.parse_object(lines[n - 1].removeprefix(f"{pod}/server: "))

    product = row(seq["product"][1])
    first, last = seq["post"]
    post = row(last)
    found = []
    for i in range(first + 1, last):
        line = lines[i - 1].removeprefix(f"{pod}/server: ")
        if not line.lstrip().startswith("{"):
            continue
        obj = holmes_io.parse_object(line)
        if (
            obj.get("http.req.id") != post["http.req.id"]
            or obj.get("message") != "adding to cart"
        ):
            continue
        if (
            obj.get("session") != post["session"]
            or obj.get("http.req.path") != "/cart"
            or obj.get("http.req.method") != "POST"
        ):
            return "conflict"
        found.append(obj.get("product"))
    if not found:
        return "unknown"
    if (
        len(found) != 1
        or not isinstance(found[0], str)
        or not re.fullmatch("[A-Z0-9]{10}", found[0])
        or product["http.req.path"] != "/product/" + found[0]
    ):
        return "conflict"
    return "same"


def measure(values):
    """Store only count and twice the median; all input times are integer ms."""
    if any(v < 0 or int(v) != v for v in values):
        raise ValueError("expected whole milliseconds")
    return [len(values), int(2 * median(values)) if values else 0]


def summarize_visits(record, trace, events):
    observed = catalog_scope.observed_images(record, events, trace["turns"])
    pairs = redirects.sequences(record, trace)
    if not pairs:
        return []
    params = {}
    validated = reviewed_events(record, trace, params)
    pages = {
        e["call"]: body.splitlines()
        for e, body, _, _ in validated_pages(record, validated, params, {"frontend"})
    }
    result = []
    for seq in pairs:
        call = seq["call"]
        pod = params[call]["pod_name"]
        lines = pages[call]
        product = seq["product"][1]
        post = seq["post"][1]

        def duration(line, lines=lines, pod=pod):
            return holmes_io.parse_object(
                lines[line - 1].removeprefix(f"{pod}/server: ")
            )["http.resp.took_ms"]

        result.append(
            [
                call,
                seq["visible_from"],
                product,
                post,
                duration(product),
                duration(post),
                marker(lines, pod, seq),
                bool(observed and observed[0]["frontend"] == pod),
            ]
        )
    return result


def collect():
    refs = prior.references()
    rows = []
    for name, record in base.redecision._records():
        trace = trajectory.review(record)
        events = trajectory.observation_events(record)
        pages = [
            list(page_completions(record, event, body))
            for event, body, _ in visible_log_pages(record, events, ("frontend",))
        ]
        if base.counts(pages) != refs[name]["counts"]:
            raise ValueError("changed samples")
        groups, valid = route_contrast.resolve(pages)
        products = measure([c.ms for c in valid.values() if base.route(c) == "P"])
        adds = measure(
            [c.ms for c in valid.values() if route_contrast.kind(c) == "add302"]
        )
        rows.append(
            {
                "run": name,
                "abstain": trace["state"] == "abstain",
                "P": products,
                "A": adds,
                "slow": groups["add302"][1],
                "pairs": summarize_visits(record, trace, events),
            }
        )
    return rows


def pick(p, a):
    if min(p[0], a[0]) < 2 or a[1] < 360:
        return None
    return nearest(Fraction(p[1], a[1]))


def nearest(ratio):
    square = ratio**2
    return ("directory" if square > 6 else "basket") if square != 6 else None


def paired(times, individual=False):
    p = measure([pair[0] for pair in times])
    a = measure([pair[1] for pair in times])
    default = pick(p, a)
    if not individual or not default:
        return default
    if any(y == 0 for _, y in times):
        return None
    return nearest(median(Fraction(x, y) for x, y in times))


def stable(times):
    choice = paired(times)
    if choice and all(
        paired(times[:i] + times[i + 1 :]) == choice for i in range(len(times))
    ):
        return choice
    return None


def policy(r):
    pairs = [p for p in r["pairs"] if p[6] != "conflict"]
    times = [(p[4], p[5]) for p in pairs]
    same = [(p[4], p[5]) for p in pairs if p[6] == "same"]
    return {
        "paired": paired(times),
        "stable": stable(times),
        "same": paired(same),
        "individual": paired(times, True),
        "independent": pick(r["P"], r["A"]),
    }


def verify(rows):
    refs = prior.references()
    last = json.loads(prior.LEDGER.read_text(encoding="utf-8"))
    prior.summarize(last)
    if [r["run"] for r in rows] != list(refs):
        raise ValueError("wrong cohort")
    for r, old in zip(rows, last, strict=True):
        source = refs[r["run"]]
        if (
            r["slow"] != old["slow"]
            or r["P"][0] != sum(source["counts"]["P"])
            or r["A"][0] != old["fast"] + old["slow"]
            or any(
                len(v) != 2
                or any(type(x) is not int or x < 0 for x in v)
                or (v[0] == 0 and v[1])
                for v in (r["P"], r["A"])
            )
            or type(r["abstain"]) is not bool
            or (r["abstain"] and r["pairs"])
            or len(r["pairs"]) > min(r["P"][0], r["A"][0])
        ):
            raise ValueError("inconsistent population")
        seen = set()
        for pair in r["pairs"]:
            n, t, p, a, x, y, status, image = pair
            if (
                any(type(i) is not int or i <= 0 for i in (n, t, p, a))
                or p >= a
                or t not in source["page_turns"]
                or any(type(i) is not int or i < 0 for i in (x, y))
                or type(image) is not bool
                or status not in {"same", "unknown", "conflict"}
                or (n, p) in seen
                or (n, a) in seen
            ):
                raise ValueError("bad pair")
            seen.update(((n, p), (n, a)))


def evaluate(rows):
    verify(rows)
    decisions = {r["run"]: policy(r) for r in rows}
    slow = [r["run"] for r in rows if r["slow"]]
    expected = {}
    for n in slow:
        services = base.TARGETS[n.split("-")[0]]
        if prior.CATALOG in services:
            expected[n] = "directory"
        elif services & {prior.CART, "redis-cart"}:
            expected[n] = "basket"
        else:
            raise ValueError("outside both paths")
    metrics = {}
    for key in next(iter(decisions.values())):
        correct = sum(decisions[n][key] == expected[n] for n in slow)
        skipped = sum(decisions[n][key] is None for n in slow)
        extra = sum(
            d[key] is not None for n, d in decisions.items() if n not in expected
        )
        metrics[key] = [correct, len(slow) - skipped - correct, skipped, extra]
    return {"totals": metrics, "decisions": decisions}


def emit(rows):
    verify(rows)
    return "[\n" + ",\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n]\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--emit", action="store_true")
    g.add_argument("--source", action="store_true")
    opts = p.parse_args()
    if opts.emit:
        print(emit(collect()), end="")
        return
    s = LEDGER.read_text(encoding="utf-8")
    if opts.source and emit(collect()) != s:
        raise SystemExit("Changed evidence")
    print(json.dumps(evaluate(json.loads(s)), sort_keys=True))


if __name__ == "__main__":
    main()
