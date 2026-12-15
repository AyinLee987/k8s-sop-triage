"""Replay single punctuation faults in complete FL answers. Report counts only."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from itertools import chain
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import diagnosis_draft, holmes_io

# Only scan an already parsed body. Keep offsets into the exact original string.
_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|\S')
_LINKS = {"list_and": "和", "list_or": "或者", "list_add": "外加", "list_more": "除此之外还有"}
_WITHDRAW = "\n撤回上述结论，请忽略。"
_CASES = (
    "unchanged",
    "quote_pair",
    "close_before_last",
    "close_before_other",
    *_LINKS,
    "duplicate_key",
    "truncated",
    "withdrawn",
    "withdrawn_damage",
)


def _variants(text):
    """One independent site per variant. Never reserialize the clean JSON."""
    stripped = text.strip()
    start = len(text) - len(text.lstrip())
    span = holmes_io.json_fence(stripped)
    lo, hi = (span.body_start, span.body_end) if span else (0, len(stripped))
    tokens = list(_TOKEN.finditer(text, start + lo, start + hi))
    close = tokens[-1].start()
    yield "truncated", text[:close]
    yield "withdrawn", text + _WITHDRAW
    if len(tokens) == 2:  # Empty object.
        return
    first = tokens[1]
    yield "duplicate_key", text[: first.start()] + first[0] + ":null," + text[first.start() :]

    stack, separators = [], []
    for i, token in enumerate(tokens):
        value = token[0]
        if value in ("[", "{"):
            stack.append(value)
        elif value in ("]", "}"):
            stack.pop()
        elif value.startswith('"') and tokens[i + 1][0] != ":":
            # Walk escape sequences in pairs so a literal backslash before
            # a string terminator cannot become an escaped quote.
            quotes = [token.start() + m.start() for m in re.finditer(r"\\.", value) if m[0] == '\\"']
            for a, b in zip(quotes[::2], quotes[1::2], strict=False):
                damaged = text[:a] + text[a + 1 : b] + text[b + 1 :]
                yield "quote_pair", damaged
                yield "withdrawn_damage", damaged + _WITHDRAW
        elif value == "," and len(stack) == 1:
            separators.append(token.start())
        elif value == "," and stack[-1] == "[":
            left, right = tokens[i - 1], tokens[i + 1]
            if left[0].startswith('"') and right[0].startswith('"'):
                # Replace the entire printed separator, including indentation.
                for name, word in _LINKS.items():
                    yield name, text[: left.end()] + word + text[right.start() :]

    for at in separators:
        damaged = text[:at] + "}" + text[at + 1 : close] + text[close + 1 :]
        if at == separators[-1]:
            yield "close_before_last", damaged
            yield "withdrawn_damage", damaged + _WITHDRAW
        else:
            yield "close_before_other", damaged


def _score(original, parsed, damaged, draft):
    if draft is None:
        return "abstained"
    if original == damaged:
        return "misrepaired"
    repaired = damaged
    bound = len(damaged)
    for change in reversed(draft["changes"]):
        at, old = change["offset"], change["old"]
        if not 0 <= at <= bound - len(old) or not damaged.startswith(old, at):
            return "misrepaired"
        repaired = repaired[:at] + change["new"] + repaired[at + len(old) :]
        bound = at
    if repaired == original and holmes_io.diagnosis_block(repaired) == (parsed, "complete"):
        return "restored"
    return "misrepaired"


def replay(answers):
    """Count affected answers separately from dependent trials within each answer."""
    cases = {
        name: {
            "applicable": 0,
            "trials": 0,
            "restored": 0,
            "abstained": 0,
            "misrepaired": 0,
            "misrepaired_answers": 0,
        }
        for name in _CASES
    }
    statuses = Counter()
    drafts = 0
    for text in answers:
        parsed, status = holmes_io.diagnosis_block(text)
        statuses[status] += 1
        original = diagnosis_draft.suggest(text)
        drafts += original is not None
        if status != "complete":
            continue
        seen, errors = set(), set()
        for name, damaged in chain([("unchanged", text)], _variants(text)):
            row = cases[name]
            row["applicable"] += name not in seen
            seen.add(name)
            row["trials"] += 1
            draft = original if name == "unchanged" else diagnosis_draft.suggest(damaged)
            outcome = _score(text, parsed, damaged, draft)
            row[outcome] += 1
            if outcome == "misrepaired" and name not in errors:
                errors.add(name)
                row["misrepaired_answers"] += 1
    return {
        "originals": {
            "total": statuses.total(),
            "complete": statuses["complete"],
            "incomplete": statuses.total() - statuses["complete"],
            "statuses": dict(statuses),
            "existing_drafts": drafts,
        },
        "cases": cases,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, help="create a new JSON file instead of printing counts")
    args = cli.parse_args(argv)
    try:
        paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
        report = replay(holmes_io.read_response(path)["result"] for path in paths)
        payload = json.dumps(report, indent=2) + "\n"
        if args.out is None:
            print(payload, end="")
        else:
            with args.out.open("x", encoding="utf-8", newline="\n") as out:
                out.write(payload)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        cli.exit(2, "Replay failed. Check FL records and use a new output path.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
