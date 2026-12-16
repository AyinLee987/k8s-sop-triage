"""Export an offline, position-linked log handoff from one FL learning file or the fixed cohort."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.trajectory_cost import DEFAULT, sources
from triage import handoff_subject
from triage.holmes_io import read_response

TEMPLATE = Path(__file__).with_suffix(".html")
MARKER = "<!--HANDOFF-->"


def collect(src):
    runs = []
    for path in sources(src):
        result = handoff_subject.inspect(read_response(path))
        if not result:
            raise ValueError("cannot verify log history")
        runs.append({"name": path.stem, **result})
    return runs


def render(runs):
    template = TEMPLATE.read_text(encoding="utf8")
    if template.count(MARKER) != 1:
        raise ValueError("invalid view template")
    payload = json.dumps(runs, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return template.replace(MARKER, payload.replace("<", r"\u003c"))


def build(src, out):
    if out.suffix.lower() != ".html":
        raise ValueError("expected HTML destination")
    runs = collect(src)
    page = render(runs)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf8", newline="\n") as f:
        f.write(page)
    return {
        "runs": len(runs),
        "pages": sum(len(r["pages"]) for r in runs),
        "claims": sum(len(r["claims"] or []) for r in runs),
        "without_claim_index": sum(r["claims"] is None for r in runs),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?", default=DEFAULT)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.source, args.out)))
    except (
        TypeError,
        ValueError,
        OSError,
        RecursionError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
    ) as exc:
        parser.exit(
            2, f"Could not build handoff ({type(exc).__name__}). Check FL inputs and use a fresh path.\n"
        )


if __name__ == "__main__":
    main()
