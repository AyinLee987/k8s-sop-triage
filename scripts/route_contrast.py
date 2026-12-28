"""Locate support for route comparisons within visible, verified log pages."""

import argparse
import json
from collections import defaultdict
from pathlib import Path

from scripts import exclusion_routes as base
from triage import holmes_io, log_handoff, tool_coach, traffic_scope, trajectory
from triage.frontend_failures import visible_log_pages
from triage.request_sample import page_completions

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "ROUTE_CONTRAST.json"
KINDS = ("four", "status", "add302", "set302", "other200", "other", "health")
ARMS = {
    "original": ("four",),
    "allow_status": ("four", "status"),
    "allow_route": ("four", "other200"),
    "user": KINDS[:-1],
    "visible": KINDS,
}


def kind(c):
    if traffic_scope.is_health(c.path, c.session):
        return "health"
    if base.route(c._replace(status=200)):
        return "four" if c.status == 200 else "status"
    if c.method == "POST" and c.status == 302:
        if c.path == "/cart":
            return "add302"
        if c.path == "/setCurrency":
            return "set302"
    return "other200" if c.status == 200 else "other"


def resolve(pages):
    """Track conflicts across a visible prefix, before filtering the sample."""
    known = {}
    valid = {}
    for page in pages:
        for req, c in page:
            if known.setdefault(req, c) != c:
                known[req] = None
    groups = {k: [0, 0] for k in KINDS}
    for req, c in known.items():
        if c is not None:
            valid[req] = c
            groups[kind(c)][int(c.ms >= 180)] += 1
    return groups, valid


def prefixes(pages):
    """Only compare requests on the very same page; never export the SKU."""
    evidence = {}
    latest = {}
    for at in sorted({turn for turn, _ in pages}):
        prefix = [rows for turn, rows in pages if turn <= at]
        _, valid = resolve(prefix)
        latest = {}
        for page in prefix:
            scope = defaultdict(set)
            for req, c in page:
                if req in valid and (r := base.route(c)):
                    scope[(r, c.path)].add(c.ms >= 180)
            for (r, _), values in scope.items():
                if len(values) == 2:
                    evidence.setdefault(r, at)
                    latest[r] = True
    return {r: [turn, r in latest] for r, turn in sorted(evidence.items())}


def metadata(entry, pos):
    if (
        entry["state"] not in {"omitted", "displayed"}
        or entry.get("service") != "frontend"
        or entry["multiple_containers"]
    ):
        raise ValueError("unsupported page")
    if pos["turn"] != entry["turn"] or pos["visible_from"] != entry["visible_from"]:
        raise ValueError("inconsistent chronology")
    removed = [entry["losses"][key] for key in ("include", "exclude", "time")]
    if entry["total"] != sum(removed) + entry["omitted"] + entry["shown"]:
        raise ValueError("inconsistent totals")
    return [
        pos["issued"],
        entry["call"],
        pos["turn"],
        pos["visible_from"],
        entry["total"],
        *removed,
        entry["omitted"],
        entry["shown"],
    ]


def replay(record, ref):
    hist = holmes_io.evidence_history(record)
    positions = {
        req["id"]: pos for pos, req, _ in tool_coach._arrivals(hist, latest_only=False)
    }
    meta = {row["call"]: row for row in log_handoff.inspect(record)["rows"]}
    pages = []
    info = []
    for event, body, _ in visible_log_pages(
        record, trajectory.observation_events(record), ("frontend",)
    ):
        n = event["call"]
        pos = positions[record["tool_calls"][n - 1]["tool_call_id"]]
        info.append(metadata(meta[n], pos))
        pages.append((pos["visible_from"], list(page_completions(record, event, body))))
    if [t for t, _ in pages] != ref["page_turns"] or base.counts(
        rows for _, rows in pages
    ) != ref["counts"]:
        raise ValueError("changed page selection")
    groups, _ = resolve(rows for _, rows in pages)
    return {
        "run": ref["run"],
        "groups": groups,
        "contrast": prefixes(pages),
        "pages": info,
    }


def reference():
    source = json.loads(base.LEDGER.read_text(encoding="utf-8"))
    base.validate(source)
    return {r["run"]: r for r in source if len(r["fields"]) >= 2}


def collect():
    refs = reference()
    return [
        replay(data, refs[name])
        for name, data in base.redecision._records()
        if name in refs
    ]


def margins(r):
    return {
        arm: [sum(r["groups"][key][i] for key in fields) for i in range(2)]
        for arm, fields in ARMS.items()
    }


def summarize(rows):
    refs = reference()
    if len(rows) != 9 or [r["run"] for r in rows] != list(refs):
        raise ValueError("wrong cohort")
    pages = [page for r in rows for page in r["pages"]]
    for r in rows:
        ref = refs[r["run"]]
        groups = r["groups"]
        if (
            set(groups) != set(KINDS)
            or any(
                len(v) != 2 or any(type(n) is not int or n < 0 for n in v)
                for v in groups.values()
            )
            or groups["four"]
            != [sum(v[i] for v in ref["counts"].values()) for i in (0, 1)]
            or [p[3] for p in r["pages"]] != ref["page_turns"]
            or len({p[0] for p in r["pages"]}) != len(r["pages"])
            or len({p[1] for p in r["pages"]}) != len(r["pages"])
        ):
            raise ValueError("wrong projection")
        for k, (turn, retained) in r["contrast"].items():
            if (
                k not in tuple(base.ROUTES)
                or type(turn) is not int
                or turn not in ref["page_turns"]
                or type(retained) is not bool
                or (retained and not all(ref["counts"][k]))
            ):
                raise ValueError("unverified contrast")
    for page in pages:
        if (
            len(page) != 10
            or any(type(v) is not int or v < 0 for v in page)
            or not all(page[:4])
            or page[2] >= page[3]
            or page[4] != sum(page[5:])
            or not page[-1]
        ):
            raise ValueError("invalid display counts")
    return {
        "pages": len(pages),
        "loss_pages": {
            k: sum(p[i] > 0 for p in pages)
            for i, k in enumerate(("include", "exclude", "time", "display"), 5)
        },
        "both": {key: [r["run"] for r in rows if all(margins(r)[key])] for key in ARMS},
        "within_page": {r["run"]: r["contrast"] for r in rows if r["contrast"]},
    }


def emit(rows):
    summarize(rows)
    return "[\n" + ",\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n]\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--emit", action="store_true")
    group.add_argument("--source", action="store_true")
    args = p.parse_args()
    if args.emit:
        print(emit(collect()), end="")
        return
    data = LEDGER.read_text(encoding="utf-8")
    if args.source and emit(collect()) != data:
        raise SystemExit("Source mismatch")
    print(json.dumps(summarize(json.loads(data)), sort_keys=True))


if __name__ == "__main__":
    main()
