"""Locate shell argument syntax errors in pinned ITBench SRE sessions.

A local parse failure and a matching, uniquely bound protocol rejection are
separate observations. Publish only counts. Never run or display a request.
"""

from __future__ import annotations

import json
import re
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import itbench_receipts as base
from triage import holmes_io
from triage.redecision import require

# serde_json 1.0.145, error.rs. Only fixed diagnostics, no dynamic error text.
_DIAGNOSTICS = {
    "invalid escape": "escape",
    "expected `,` or `]`": "comma",
    "expected `,` or `}`": "comma",
    "expected `:`": "colon",
    "expected value": "value",
    "key must be a string": "key",
    "trailing characters": "extra",
    "trailing comma": "trailing",
    "EOF while parsing a list": "eof",
    "EOF while parsing an object": "eof",
    "EOF while parsing a string": "eof",
    "EOF while parsing a value": "value_eof",
    "missing field `command`": "missing_command",
}
_REJECTION = re.compile(
    r'failed to parse function arguments: Error\("('
    + "|".join(map(re.escape, _DIAGNOSTICS))
    + r')", line: ([1-9][0-9]{0,6}), column: (0|[1-9][0-9]{0,6})\)'
)
_LOCAL = {
    "Invalid \\escape": "escape",
    "Expecting ',' delimiter": "comma",
    "Expecting ':' delimiter": "colon",
    "Expecting value": "value",
    "Expecting property name enclosed in double quotes": "key",
    "Extra data": "extra",
}
_PAIRED = ("zero", "nonzero", "unknown")
_END_VALUE = ("blank", "whitespace", "unfinished_value")


def _argument(raw):
    if raw is None:
        return "absent", None
    if not isinstance(raw, str):
        return "not_text", None
    try:
        value = holmes_io.parse_json(raw)
    except json.JSONDecodeError as error:
        if error.msg == "Expecting value" and error.pos == len(raw):
            if not raw:
                return "blank", 0
            return ("unfinished_value" if raw.strip(" \r\n\t") else "whitespace"), error.pos
        return _LOCAL.get(error.msg, "other_syntax"), error.pos
    except (RecursionError, OverflowError):
        return "limit", None
    except ValueError as error:
        if str(error) == "ambiguous output":
            return "duplicate", None
        if str(error) == "invalid JSON number":
            return "nonstandard", None
        return "limit", None
    if not isinstance(value, dict):
        return "not_object", None
    return ("object" if value else "empty"), None


def _reply(records, call):
    if call.receipt is None:
        return "unbound", None
    if call.status != "unknown":
        return call.status, None
    raw = records[call.receipt - 1]["payload"].get("output")
    match = _REJECTION.fullmatch(raw) if isinstance(raw, str) else None
    if match:
        reason, line, column = match.groups()
        return "reject_" + _DIAGNOSTICS[reason], (int(line), int(column))
    return "unknown", None


def _location(raw, pos, reason):
    # Python reports the backslash. serde_json reads the offending escaped byte.
    # For delimiter errors the offending byte is peeked. Do not approximate
    # non-ASCII escape targets or newlines. At EOF, peek is capped at length.
    if reason in _END_VALUE:
        try:
            return raw.count("\n") + 1, len(raw.rpartition("\n")[2].encode("utf-8"))
        except UnicodeEncodeError:
            return None
    index = pos + int(reason == "escape")
    if index >= len(raw) or not raw[index].isascii() or raw[index] in "\r\n":
        return None
    start = raw.rfind("\n", 0, index) + 1
    try:
        return raw.count("\n", 0, start) + 1, len(raw[start : index + 1].encode("utf-8"))
    except UnicodeEncodeError:
        return None


def _one_escape(raw, pos, later):
    fixed = base._object(raw[:pos] + "\\" + raw[pos:])
    observed = base._object(later.arguments)
    if not fixed or not observed:
        return False
    try:
        return holmes_io._same_json(fixed, observed)
    except (UnicodeError, RecursionError, OverflowError, ValueError):
        return False


def _followup(c, pos, reason, shells, lines, barriers, forms):
    i = bisect_right(lines, c.receipt)
    if i == len(shells) or shells[i].segment != c.segment:
        return {"state": "boundary" if base._next(barriers, c.receipt) else "none"}
    later = shells[i]
    if later.context <= c.receipt:
        return {"state": "same_context"}
    return {
        "next": later.issued,
        "state": later.status,
        "form": forms[later.issued][0],
        "one_escape": reason == "escape" and _one_escape(c.arguments, pos, later),
    }


def _summarize_followups(positions, shells, counts):
    calls = {c.issued: c for c in shells}
    confirmed = {p["issued"]: p["reason"] for p in positions}
    successors = set()
    repeats = set()
    for row in positions:
        follow = row["followup"]
        if "next" not in follow:
            continue
        source, target = row["issued"], follow["next"]
        if target not in successors:
            successors.add(target)
            outcome = "rejected" if target in confirmed else follow["state"]
            counts["distinct_after_" + follow["form"] + "_" + outcome] += 1
        if confirmed.get(target) == row["reason"]:
            counts["same_reason_again"] += 1
            if calls[source].arguments == calls[target].arguments:
                repeats.add(target)
    counts["distinct_followups"] = len(successors)
    counts["distinct_identical_rejections"] = len(repeats)
    counts["sessions_repeated_identically"] = int(bool(repeats))


def scan(records):
    """Report only coordinates and fixed categories, ordered by issue number."""
    records = list(records)
    shells, barriers, notices, original = base._events(records)
    baseline = base._scan(shells, barriers, notices, original)
    counts = Counter(baseline["counts"])
    forms = {c.issued: _argument(c.arguments) for c in shells}
    lines = [c.line for c in shells]
    candidates = set()
    for link in baseline["positions"]:
        if link["state"] in _PAIRED and link["relation"] == "unknown":
            candidates.add(link["next"])
            counts["link_from_" + forms[link["issued"]][0]] += 1
            counts["link_to_" + forms[link["next"]][0]] += 1
    counts["distinct_candidates"] = len(candidates)
    positions = []
    for c in shells:
        reason, pos = forms[c.issued]
        receipt, coords = _reply(records, c)
        counts["form_" + reason] += 1
        counts["receipt_" + receipt] += 1
        counts["joint_" + reason + "_" + receipt] += 1
        if c.issued in candidates:
            counts["candidate_" + reason + "_" + receipt] += 1
        if pos is None:
            continue
        counts["syntax"] += 1
        if receipt in ("zero", "nonzero"):
            counts["conflicting_exit"] += 1
        expected = "value_eof" if reason in _END_VALUE else reason
        if receipt != "reject_" + expected:
            continue
        counts["matching_reason"] += 1
        if _location(c.arguments, pos, reason) != coords:
            counts["location_unverified"] += 1
            continue
        follow = _followup(c, pos, reason, shells, lines, barriers, forms)
        positions.append(
            {
                "issued": c.issued,
                "line": c.line,
                "receipt": c.receipt,
                "reason": reason,
                "argument_line": coords[0],
                "byte_column": coords[1],
                "followup": follow,
            }
        )
        counts["located_" + reason] += 1
        if c.issued in candidates:
            counts["located_candidates"] += 1
        counts["after_" + follow["state"]] += 1
        if "next" in follow:
            counts["after_form_" + follow["form"]] += 1
            if follow["one_escape"]:
                counts["one_escape_" + follow["state"]] += 1
    counts["located"] = len(positions)
    counts["sessions_located"] = int(bool(positions))
    _summarize_followups(positions, shells, counts)
    first_known = min(positions, key=lambda p: p["receipt"], default=None)
    if first_known:
        counts["earliest_receipt_out_of_order"] = int(first_known != positions[0])
    require(sum(v for k, v in counts.items() if k.startswith("joint_")) == counts["shells"])
    require(sum(v for k, v in counts.items() if k.startswith("link_to_")) == counts["args_unknown"])
    return {
        "counts": dict(sorted(counts.items())),
        "positions": positions,
        "first_issued": positions[0]["issued"] if positions else None,
        "first_known": first_known["issued"] if first_known else None,
    }


if __name__ == "__main__":
    base.main(analyze=scan, description=__doc__)
