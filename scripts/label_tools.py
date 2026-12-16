"""Prepare an offline, anonymized tool annotation page from an untouched v2 first-error sheet."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import blind_history, holmes_io
from triage.reviewer import digest

TEMPLATE = Path(__file__).with_suffix(".html")
MARKER = "<!--BLIND_DATA-->"


def _require(ok):
    if not ok:
        raise ValueError("mismatched annotation batch")


def collect(sheet, source):
    """Bind to the private key, then reconstruct observations from the matching raw records."""
    _require(not sheet.is_symlink() and not source.is_symlink())
    key = holmes_io.read_response(sheet / "private.json")
    _require(type(key["version"]) is int and key["version"] == 2)
    labels = holmes_io.read_response(sheet / "first-errors.json")
    rows = key["runs"]
    _require(isinstance(rows, dict) and rows)
    _require(all(re.fullmatch(r"[0-9a-f]{32}", ticket) for ticket in rows))
    batch = digest(key)
    _require(labels == {"batch": batch, "first_errors": dict.fromkeys(rows)})
    runs, seen = {}, set()
    for ticket, row in rows.items():
        name = row["source"]
        _require(
            isinstance(name, str) and re.fullmatch(r"(?:FL[0-9]+-r[1-9][0-9]*|incident|trace)\.json", name)
        )
        _require(name not in seen)
        seen.add(name)
        path = source / name if source.is_dir() else source
        _require(path.name == name)
        raw = holmes_io.read_response(path)
        _require(digest(raw) == row["record_digest"])
        history = blind_history.project(raw)
        if history is not None:
            _require(holmes_io._same_json(row["turns"], history["turns"]))
            _require(holmes_io._same_json(row["call_turns"], [item["turn"] for item in history["events"]]))
        runs[ticket] = history
    return {"batch": batch, "runs": runs}


def render(payload):
    template = TEMPLATE.read_text(encoding="utf8")
    _require(template.count(MARKER) == 1)
    data = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return template.replace(
        MARKER, data.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    )


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("sheet", type=Path)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        payload = collect(args.sheet, args.source)
        page = render(payload)
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(page)
    except (ValueError, TypeError, OSError, KeyError, IndexError, AttributeError, RecursionError):
        cli.exit(2, "Cannot verify the blank v2 sheet, original records or output path.\n")
    runs = payload["runs"]
    print(json.dumps({"runs": len(runs), "available": sum(r is not None for r in runs.values())}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
