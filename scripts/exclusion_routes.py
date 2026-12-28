"""Offline priority audit at submission. Public input carries no requests or free text."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from scripts import exclusion_spectra, redecision, trajectory_cost
from triage import checkout_exclusions, holmes_io, traffic_scope, trajectory
from triage.frontend_failures import visible_log_pages
from triage.request_sample import page_completions

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "EXCLUSION_ROUTES.json"
ROUTES = "HPCO"
METHODS = ("all", "slow_only", "service", "operation", "reduced")
COHORT = tuple(Path(n).stem for n in trajectory_cost.FILES)
# Scoring only, after locking every recommendation. Service agreement does
# not mean that a particular rejected mechanism should have been confirmed.
TARGETS = {
    "FL02": {"cartservice"},
    "FL03": {"redis-cart"},
    "FL04": {"frontend", "productcatalogservice"},
    "FL05": {"checkoutservice"},
    "FL06": {"shippingservice"},
    "FL07": {"currencyservice"},
    "FL09": {"productcatalogservice"},
    "FL10": {"paymentservice"},
}


def route(c):
    if c is None or c.status != 200 or traffic_scope.is_health(c.path, c.session):
        return None
    if c.method == "GET" and re.fullmatch(r"/product/[A-Z0-9]{10}", c.path):
        return "P"
    return {
        ("GET", "/"): "H",
        ("GET", "/cart"): "C",
        ("POST", "/cart/checkout"): "O",
    }.get((c.method, c.path))


def counts(pages):
    """A conflicting or unreadable copy invalidates the ID across all pages."""
    seen = {}
    for page in pages:
        for req, c in page:
            if seen.setdefault(req, c) != c:
                seen[req] = None
    table = {r: [0, 0] for r in ROUTES}
    for c in seen.values():
        if key := route(c):
            table[key][int(c.ms >= 180)] += 1
    return table


def exclusions(report):
    if report is None:
        return {}, 0
    # A name in an opaque mixed field or a root is a veto, never a candidate.
    roots = {
        s for ref in report["root_causes"] for s in trajectory.services(ref["object"])
    }
    claims = report.get("not_causes", [])
    uses = Counter(s for ref in claims for s in trajectory.services(ref["object"]))
    result = {}
    opaque = 0
    for i, ref in enumerate(claims):
        names = checkout_exclusions._objects(ref["object"])
        if not names:
            opaque += 1
        for s in names:
            if s in exclusion_spectra.SERVICES and uses[s] == 1 and s not in roots:
                result[s] = i
    return result, opaque


def snapshot(name, record):
    history = holmes_io.evidence_history(record)
    events = trajectory.observation_events(record)
    if not history or history[-1]["role"] != "assistant" or events is None:
        raise ValueError("unmatched evidence")
    turn = sum(row["role"] == "assistant" for row in history)
    pages = list(visible_log_pages(record, events, ("frontend",)))
    if any(not 1 <= e["visible_from"] <= turn for e, _, _ in pages):
        raise ValueError("unavailable reply")
    table = counts(page_completions(record, e, body) for e, body, _ in pages)
    report = trajectory.parse_report(record)
    fields, opaque = exclusions(report)
    prior = None
    if name == "FL04-r3":
        pending = {k: v for k, v in history[-1].items() if k != "token_count"}
        note = checkout_exclusions.review(history[:-1], pending)
        if not note or note["turn"] != turn:
            raise ValueError("old review missing")
        (question,) = note["questions"]
        names = sorted(question["review"])
        if not names or any(
            question["field"] != f"not_causes.{fields.get(s)}.why" or s not in fields
            for s in names
        ):
            raise ValueError("wrong field")
        prior = {"names": names, "visible": note["source"]["visible_from"]}
    return {
        "run": name,
        "turn": turn,
        "parsed": report is not None,
        "opaque": opaque,
        "page_turns": [e["visible_from"] for e, _, _ in pages],
        "counts": table,
        "fields": fields,
        "prior": prior,
    }


def collect():
    return [snapshot(name, data) for name, data in redecision._records()]


def validate(rows):
    if [r["run"] for r in rows] != list(COHORT):
        raise ValueError("wrong learning cohort")

    def positive(i):
        return type(i) is int and i > 0

    for r in rows:
        fields = r["fields"]
        if (
            not positive(r["turn"])
            or type(r["parsed"]) is not bool
            or type(r["opaque"]) is not int
            or r["opaque"] < 0
            or not all(positive(i) and i <= r["turn"] for i in r["page_turns"])
            or not r["parsed"]
            and (fields or r["opaque"])
            or not set(fields) <= exclusion_spectra.SERVICES
            or any(type(i) is not int or i < 0 for i in fields.values())
            or set(r["counts"]) != set(ROUTES)
            or any(
                len(pair) != 2 or any(type(i) is not int or i < 0 for i in pair)
                for pair in r["counts"].values()
            )
            or not r["page_turns"]
            and any(sum(pair) for pair in r["counts"].values())
        ):
            raise ValueError("invalid public record")
        if r["run"] == "FL04-r3":
            known = [
                "currencyservice",
                "paymentservice",
                "productcatalogservice",
                "shippingservice",
            ]
            if (
                r["prior"] != {"names": known, "visible": 8}
                or r["turn"] != 18
                or any(fields.get(s) != 5 for s in known)
            ):
                raise ValueError("unbound primary comparison")
        elif r["prior"] is not None:
            raise ValueError("unexpected primary comparison")


def choose(r, *, primary=False):
    names = tuple(sorted(r["prior"]["names"] if primary else r["fields"]))
    table = {k: tuple(v) for k, v in r["counts"].items()}
    return {m: exclusion_spectra.rank(table, names, m) for m in METHODS}


def evaluate(rows):
    validate(rows)
    (prior,) = (r for r in rows if r["prior"])
    view = choose(prior, primary=True)
    decisions = [(r, choose(r)) for r in rows]
    targets = Counter()
    stats = {m: Counter() for m in METHODS}
    by_case = {}
    details = {}
    for r, decision in decisions:
        case = r["run"].split("-")[0]
        actual = TARGETS[case] & r["fields"].keys()
        n = len(r["fields"])
        targets.update(
            trials=1,
            parsed=int(r["parsed"]),
            opaque=r["opaque"],
            with_opaque=int(r["opaque"] > 0),
            candidates=n,
            multi=int(n >= 2),
            single=int(n == 1),
            empty=int(n == 0),
            any_target=int(bool(actual)),
            target_positions=len(actual),
            multi_target_positions=len(actual) if n >= 2 else 0,
            pages=len(r["page_turns"]),
            requests=sum(sum(v) for v in r["counts"].values()),
        )
        simple = decision["service"][0]
        method = decision["operation"][0]
        reduced = decision["reduced"][0]
        targets.update(
            operation_changes=int(simple != method),
            sensitivity_changes=int(reduced != method),
        )
        group = by_case.setdefault(case, Counter())
        group.update(trials=1, multi=int(n >= 2), candidates=n, targets=len(actual))
        for m, (names, reason) in decision.items():
            keep = actual.intersection(names)
            stats[m].update({reason: 1})
            stats[m].update(
                checks=len(names),
                kept=len(keep),
                lost=len(actual) - len(keep),
                no_target_checks=0 if actual else len(names),
                ranked_without_target=int(not actual and reason == "ranked"),
                unmatched_checks=len(names) - len(keep),
            )
            group[m] += len(names)
            group[m + "_kept"] += len(keep)
        if actual or n >= 2:
            details[r["run"]] = {"truth": sorted(actual), "choices": decision}
    return {
        "prior": view,
        "denominators": targets,
        "methods": stats,
        "cases": by_case,
        "details": details,
    }


def encode(rows):
    validate(rows)
    return "[\n" + ",\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n]\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    args = p.add_mutually_exclusive_group()
    args.add_argument(
        "--source",
        action="store_true",
        help="Verify against the private FL transcripts",
    )
    args.add_argument(
        "--emit",
        action="store_true",
        help="Print the private replay's aggregate ledger only",
    )
    mode = p.parse_args()
    if mode.emit:
        print(encode(collect()), end="")
        return
    body = LEDGER.read_text(encoding="utf-8")
    if mode.source and encode(collect()) != body:
        raise SystemExit("Learning evidence has changed")
    rows = json.loads(body)
    if encode(rows) != body:
        raise SystemExit("Noncanonical ledger")
    print(json.dumps(evaluate(rows), sort_keys=True))


if __name__ == "__main__":
    main()
