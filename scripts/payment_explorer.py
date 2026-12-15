"""Build the offline payment clock explorer from the same learning traces as the timeline."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.review_worker import validate_trace
from scripts.trajectory_cost import DEFAULT, sources
from triage.holmes_io import read_response
from triage.payment_review import inspect
from triage.trajectory import review

TEMPLATE = Path(__file__).with_suffix(".html")
MARKER = "<!--WINDOWS-->"
PAIR_KEYS = ("order_start", "charge", "order_to_success_ns", "from_invoked_ns", "from_processed_ns")
PAGE_KEYS = ("call", "visible_from", "blocks", "shown", "available")


def _select(data, keys):
    # Project an explicit numeric allowlist. All client arithmetic uses integer ns.
    result = {k: data[k] for k in keys}
    if any(type(x) is not int or abs(x) >= 2**50 for x in result.values()):
        raise ValueError("unsupported counter or interval")
    return result


def collect(src):
    groups = []
    skipped = 0
    for path in sources(src):
        raw = read_response(path)
        trace = review(raw)
        validate_trace(trace)
        note = inspect(raw, trace)
        if not note:
            continue
        for item in note["comparisons"]:
            if item["state"] != "compare":
                skipped += 1
                continue
            groups.append(
                {
                    "name": path.stem,
                    **_select(item, ("with_other_pair", "cap_ns")),
                    "checkout": _select(item["checkout"], PAGE_KEYS),
                    "payment": _select(item["payment"], PAGE_KEYS),
                    "pairs": [_select(pair, PAIR_KEYS) for pair in item["pairs"]],
                }
            )
    if not groups:
        raise ValueError("no eligible payment page pairs")
    groups.sort(key=lambda row: -len(row["pairs"]))
    return {"groups": groups, "skipped": skipped}


def render(data):
    template = TEMPLATE.read_text(encoding="utf8")
    if template.count(MARKER) != 1:
        raise ValueError("invalid payment viewer template")
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return template.replace(MARKER, payload.replace("<", r"\u003c"))


def build(src, out):
    if out.suffix.lower() != ".html":
        raise ValueError("expected an HTML destination")
    data = collect(src)
    text = render(data)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf8", newline="\n") as stream:
        stream.write(text)
    return {"views": len(data["groups"]), "skipped": data["skipped"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?", default=DEFAULT)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.source, args.out)))
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(
            2, f"Payment explorer unavailable ({type(exc).__name__}). Check inputs and use a new path.\n"
        )


if __name__ == "__main__":
    main()
