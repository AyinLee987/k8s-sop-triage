"""One-off FL workload audit for Python 3.12. Parse patterns as data. No dynamic regex execution."""

import json
import re
import sys
from argparse import Namespace
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if sys.version_info[:2] != (3, 12):
    raise SystemExit("This offline parser check is pinned to Python 3.12.")

from re import _parser as parser

from scripts import dispatch_review
from triage import log_retry_bounds, query_review


def _sample(nodes, first=True):
    text = ""
    for i, (kind, arg) in enumerate(nodes):
        if kind is parser.LITERAL:
            piece = chr(arg)
        elif kind is parser.AT and arg is parser.AT_BEGINNING and i == 0 and first:
            piece = ""
        elif kind is parser.ANY:
            piece = "x"
        elif kind is parser.IN:
            op, val = arg[0]
            if op is parser.LITERAL:
                piece = chr(val)
            elif op is parser.RANGE:
                piece = chr(val[0])
            elif op is parser.CATEGORY and val is parser.CATEGORY_DIGIT:
                piece = "0"
            elif op is parser.CATEGORY and val is parser.CATEGORY_SPACE:
                piece = " "
            else:
                raise ValueError
        elif kind is parser.SUBPATTERN and arg[1:3] == (0, 0):
            piece = _sample(arg[3], False)
        elif kind is parser.BRANCH:
            piece = _sample(arg[1][0], False)
        elif kind is parser.MAX_REPEAT and arg[0] < 12:
            piece = _sample(arg[2], False) * arg[0]
        else:
            raise ValueError
        text += piece
        if len(text) > 512:
            raise ValueError
    return text


def witness(inc, exc):
    # Exclusion must be a case-insensitive disjunction of plain ASCII fragments.
    if not all(0 < len(x) <= 512 and x.isascii() and x.isprintable() for x in (inc, exc)):
        return False
    # Leave flags, lookaround, special groups and backreferences unexamined.
    if "(?" in inc or re.search(r"\\[1-9]", inc):
        return False
    if not re.fullmatch(r'(?:[a-zA-Z0-9 _:/="-]|\\[.{])+(\|(?:[a-zA-Z0-9 _:/="-]|\\[.{])+)*', exc):
        return False
    forbidden = exc.lower().replace(r"\.", ".").replace(r"\{", "{").split("|")
    try:
        parsed = parser.parse(inc, re.IGNORECASE)
        if parsed.state.flags != (re.IGNORECASE | re.UNICODE):
            return False
        text = _sample(parsed)
    except (re.error, ValueError, OverflowError, RecursionError):
        return False
    return bool(
        text and text.isascii() and text.isprintable() and not any(s in text.lower() for s in forbidden)
    )


def run():
    counts = Counter()
    for _, h in dispatch_review._inputs(Namespace(stdin=False, run=None, learn=True)):
        counts["histories"] += 1
        for msg in h:
            if msg["role"] != "assistant":
                continue
            for req in msg.get("tool_calls") or []:
                fn = req["function"]
                if fn["name"] != "fetch_pod_logs":
                    continue
                counts["logs"] += 1
                args = query_review._object(fn["arguments"])
                if args is None:
                    counts["unreadable"] += 1
                    continue
                if not {"filter", "exclude_filter"} <= args.keys():
                    counts["missing"] += 1
                    continue
                a, b = args["filter"], args["exclude_filter"]
                if not all(isinstance(x, str) and x for x in [a, b]):
                    counts["one_or_no_filter"] += 1
                    continue
                counts["both"] += 1
                if any(log_retry_bounds._literals(x) is None for x in (a, b)):
                    counts["opaque"] += 1
                    counts["opaque_with_witness"] += int(witness(a, b))
                if any(c in a + b for c in "()\\"):
                    counts["group_or_escape"] += 1
                    counts["group_with_witness"] += int(witness(a, b))
    return counts


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - never print a parser exception from a historical filter
        sys.exit("Could not verify the learning inputs.")
