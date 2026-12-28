"""What can slow POST /cart responses change about a checkout review?"""

import argparse
import json
from itertools import pairwise
from pathlib import Path

from scripts import exclusion_routes as base
from scripts import route_contrast
from triage import (
    catalog_scope,
    checkout_exclusions,
    checkout_markers,
    checkout_pairing,
    holmes_io,
    series_followup,
    tool_coach,
    trajectory,
)
from triage.frontend_failures import _sources
from triage.request_sample import page_completions

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "ADD_REQUEST_REVIEW.json"
CATALOG = "productcatalogservice"
CART = "cartservice"


def locate(stamps, kinds, ends):
    """Compare completion clocks, never assign a POST to a particular order."""
    if (
        not stamps
        or len(stamps) != len(kinds)
        or any(type(x) is not int for x in stamps)
        or any(a >= b for a, b in pairwise(stamps))
    ):
        raise ValueError("invalid markers")
    series = [(t, k) for t, k in zip(stamps, kinds, strict=True) if k != 2]
    matches = checkout_pairing._pairings([k for _, k in series])
    if not matches:
        raise ValueError("no balanced pairing")
    near = sum(series[0][0] <= end <= series[-1][0] for end in ends)
    inside = None
    if len(matches) == 1:
        spans = [(series[a - 1][0], series[b - 1][0]) for a, b in matches[0]]
        inside = sum(any(a <= end <= b for a, b in spans) for end in ends)
    return near, inside


def anchor(record, hist, note, ends):
    pos, req, reply = tool_coach._arrivals(hist[:-1], latest_only=False)[
        note["source"]["issued"] - 1
    ]
    if not pos.items() <= note["source"].items():
        raise ValueError("bad checkout anchor")
    args = trajectory._arguments(req)
    body, counts, window = series_followup._page(req, reply, args)
    evidence = checkout_exclusions._timing(
        body, args["pod_name"], window, counts["shown"], note
    )
    if not evidence or not evidence.items() <= note["source"].items():
        raise ValueError("inconsistent pairing")
    markers = checkout_markers._read(body, args["pod_name"])
    near, inside = locate(*markers, ends)
    (first,) = note["questions"]
    entries = trajectory.parse_report(record)["not_causes"]
    field = int(first["field"].split(".")[1])
    group = checkout_exclusions._objects(entries[field]["object"])
    if not set(first["review"]) <= set(group):
        raise ValueError("unbound exclusion")
    return {
        "field": field,
        "source_turn": pos["visible_from"],
        "group": sorted(group),
        "review": sorted(first["review"]),
        "near": near,
        "inside": inside,
        "pairs": evidence["pairs"],
    }


def inspect(record, ref):
    events = trajectory.observation_events(record)
    hist = holmes_io.evidence_history(record)
    turn = sum(m["role"] == "assistant" for m in hist)
    image = catalog_scope.observed_images(record, events, turn)
    pages = []
    for e, body, _, args, _ in _sources(record, events, ("frontend",)):
        pages.append(
            (
                e["visible_from"],
                args["pod_name"],
                list(page_completions(record, e, body)),
            )
        )
    if [t for t, _, _ in pages] != ref["page_turns"]:
        raise ValueError("page drift")
    if base.counts(items for _, _, items in pages) != ref["counts"]:
        raise ValueError("changed cohort")
    groups, valid = route_contrast.resolve(items for _, _, items in pages)
    eligible = {
        key: c
        for key, c in valid.items()
        if route_contrast.kind(c) == "add302" and c.ms >= 180
    }
    pods = {key: set() for key in eligible}
    for _, pod, items in pages:
        for key, _ in items:
            if key in pods:
                pods[key].add(pod)
    verified = {
        key: c
        for key, c in eligible.items()
        if image and pods[key] == {image[0]["frontend"]}
    }
    pending = {k: v for k, v in hist[-1].items() if k != "token_count"}
    note = checkout_exclusions.review(hist[:-1], pending)
    gate = (
        anchor(record, hist, note, [c.end for c in verified.values()]) if note else None
    )
    if bool(gate) != bool(ref["prior"]):
        raise ValueError("changed checkout result")
    return {
        "run": ref["run"],
        "fast": groups["add302"][0],
        "slow": len(eligible),
        "matched": len(verified),
        "image_turn": image[1]["visible_from"] if image else None,
        "gate": gate,
    }


def references():
    rows = json.loads(base.LEDGER.read_text(encoding="utf-8"))
    base.validate(rows)
    return {r["run"]: r for r in rows}


def collect():
    refs = references()
    return [inspect(raw, refs[name]) for name, raw in base.redecision._records()]


def policies(row):
    slow = row["slow"] > 0
    narrow = bool(row["gate"] and row["gate"]["near"] > 0)
    return {
        "catalog": (CATALOG,) if slow else (),
        "two": (CATALOG, CART) if slow else (),
        "gated": (CATALOG, CART) if narrow else (),
    }


def summarize(rows):
    refs = references()
    cross = json.loads(route_contrast.LEDGER.read_text(encoding="utf-8"))
    route_contrast.summarize(cross)
    seen = {r["run"]: r["groups"]["add302"] for r in cross}
    if [r["run"] for r in rows] != list(refs):
        raise ValueError("wrong cohort")
    for row in rows:
        run = row["run"]
        ref = refs[run]
        if (
            any(
                type(row[k]) is not int or row[k] < 0
                for k in ("fast", "slow", "matched")
            )
            or row["matched"] > row["slow"]
            or row["matched"]
            and row["image_turn"] is None
            or row["image_turn"] is not None
            and not (
                type(row["image_turn"]) is int and 0 < row["image_turn"] <= ref["turn"]
            )
            or run in seen
            and seen[run] != [row["fast"], row["slow"]]
        ):
            raise ValueError("inconsistent add counts")
        prior = ref["prior"]
        g = row["gate"]
        if prior is None:
            if g is not None:
                raise ValueError("unexpected prior")
        elif (
            not g
            or g["review"] != prior["names"]
            or g["source_turn"] != prior["visible"]
            or g["field"] != 5
            or g["group"] != sorted(s for s, i in ref["fields"].items() if i == 5)
            or g["pairs"] < 2
            or type(g["near"]) is not int
            or not 0 <= g["near"] <= row["matched"]
            or g["inside"] is not None
            and not (type(g["inside"]) is int and 0 <= g["inside"] <= g["near"])
        ):
            raise ValueError("unbound gate")
    decisions = {r["run"]: policies(r) for r in rows}
    result = {}
    for key in ("catalog", "two", "gated"):
        picks = {run: labels[key] for run, labels in decisions.items() if labels[key]}
        truth = {run: base.TARGETS[run.split("-")[0]] for run in picks}
        result[key] = {
            "runs": list(picks),
            "known": sum(run in seen for run in picks),
            "checks": sum(map(len, picks.values())),
            "matches": sum(
                len(set(names) & truth[run]) for run, names in picks.items()
            ),
            "redis": sum("redis-cart" in v for v in truth.values()),
            "frontend": sum("frontend" in v for v in truth.values()),
        }
    return result


def emit(rows):
    summarize(rows)
    return "[\n" + ",\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n]\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    arg = p.add_mutually_exclusive_group()
    arg.add_argument("--emit", action="store_true")
    arg.add_argument("--source", action="store_true")
    args = p.parse_args()
    if args.emit:
        print(emit(collect()), end="")
        return
    s = LEDGER.read_text(encoding="utf-8")
    if args.source and emit(collect()) != s:
        raise SystemExit("Archive mismatch")
    print(json.dumps(summarize(json.loads(s)), sort_keys=True))


if __name__ == "__main__":
    main()
