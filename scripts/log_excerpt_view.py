"""Show one verified local log guide entry on an interactive terminal."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import review_source
from triage import holmes_io


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unrecognised arguments and their values.
        self.exit(2, "Invalid viewing arguments. Use --help.\n")


def _positive(n):
    return type(n) is int and n > 0


def _contrast(entry, texts):
    other = entry.get("against")
    if not (
        type(other) is dict
        and type(texts) is tuple
        and len(texts) == 2
        and all(type(s) is str and s for s in texts)
        and type(entry["lines"]) is list
        and len(entry["lines"]) == 1
        and entry["first"] == []
        and type(other.get("first")) is bool
        and other["call"] != entry["call"]
        and all(
            _positive(n)
            for n in (
                entry["call"],
                entry["visible_from"],
                entry["lines"][0],
                other["call"],
                other["visible_from"],
                other["line"],
            )
        )
    ):
        return None
    origin = "first" if other["first"] else "extra"
    return (
        f"[status conflict, call={entry['call']} line={entry['lines'][0]} extra] "
        + json.dumps(texts[0], ensure_ascii=True)
        + f"\n[compare only, call={other['call']} line={other['line']} {origin}] "
        + json.dumps(texts[1], ensure_ascii=True)
    )


def _render(entry, texts):
    if entry["kind"] == "conflict":
        return _contrast(entry, texts)
    lines, first = entry["lines"], entry["first"]
    size = {"pair": 2, "line": 1, "status": 1}.get(entry["kind"])
    prefix = ""
    if entry["kind"] == "status":
        if entry.get("measure") not in ("http_500", "http_5xx") or not _positive(entry.get("claim")):
            return None
        prefix = f"[exclusion={entry['claim']} status only, no error pair or cause established] "
    if not (
        _positive(entry["call"])
        and _positive(entry["visible_from"])
        and type(texts) is tuple
        and type(lines) is list
        and type(first) is list
        and len(texts) == len(lines) == size
        and all(_positive(n) for n in (*lines, *first))
        and len(set(lines)) == len(lines)
        and len(set(first)) == len(first)
        and set(first) < set(lines)
        and lines == sorted(lines)
        and all(type(text) is str and text for text in texts)
    ):
        return None
    # Validate both members before writing either. Quoting keeps terminal
    # control sequences, embedded line breaks and bidi marks inert.
    return "\n".join(
        f"{prefix}[call={entry['call']} line={n} {'first' if n in first else 'extra'}] "
        + json.dumps(text, ensure_ascii=True)
        for n, text in zip(lines, texts, strict=True)
    )


def _select(args):
    (ticket,), (batch,), (number,) = args.ticket, args.batch, args.entry
    if not re.fullmatch(r"[a-f0-9]{32}", ticket) or not re.fullmatch(r"[1-9][0-9]*", number):
        return None
    index = int(number) - 1
    raw = review_source.load(args.source, batch, ticket)
    path = batch / "local" / ticket / "log_guide.json"
    if review_source._linked(path) or not path.is_file():
        return None
    saved = holmes_io.read_response(path)

    from triage import log_guide

    current = log_guide.locate(raw)
    if current is None:
        return None
    note, pointers = current
    if not holmes_io._same_json(saved, note):
        return None
    entries = note["entries"]
    if type(entries) is not list or type(pointers) is not tuple:
        return None
    if len(entries) != len(pointers) or index >= len(entries):
        return None
    return _render(entries[index], pointers[index])


def _display(args):
    try:
        terminal = sys.stdout
        if terminal.isatty() is not True:
            return False
        text = _select(args)
        if text is None or terminal.isatty() is not True:
            return False
        terminal.write(text + "\n")
        terminal.flush()
        return True
    except Exception:  # noqa: BLE001 - Parser, terminal and I/O exceptions may contain private text.
        return False


def main(argv=None):
    parser = _Parser(prog="log_excerpt_view.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("source", type=Path, metavar="SOURCE", help="original file or learning directory")
    parser.add_argument("--batch", required=True, type=Path, action="append", metavar="DIR", help="review root")
    parser.add_argument(
        "--ticket", required=True, action="append", metavar="HEX", help="32 lowercase hex digits"
    )
    parser.add_argument("--entry", required=True, action="append", metavar="N", help="one-based guide entry")
    if not _display(parser.parse_args(argv)):
        parser.exit(2, "Cannot display this entry. Check the local review and use an interactive terminal.\n")


if __name__ == "__main__":
    main()
