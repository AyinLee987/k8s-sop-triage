"""Show which list boundaries depend on an ambiguous punctuation preview.

Only the pre-existing bounded punctuation proposals are eligible. A split
is a competing explanation, never permission to discard the intervening word.
No reading is written back, returned as text, or treated as the original answer.
"""

from __future__ import annotations

from hashlib import sha256
from itertools import product

from triage import diagnosis_draft, holmes_io


def _splices(changes, split):
    if not split:
        return [(e["offset"], e["offset"] + len(e["old"]), e["new"]) for e in changes]
    edits = []
    for i, use_split in enumerate(split):
        a, b = changes[2 * i : 2 * i + 2]
        if use_split:
            # Interpret the quoted phrase as a damaged list separator.
            edits.append((a["offset"], b["offset"] + 1, '","'))
        else:
            edits.extend((e["offset"], e["offset"] + len(e["old"]), e["new"]) for e in (a, b))
    return edits


def _readings(text, note):
    """Follow original Unicode offsets in reverse. Never remove a protocol trailer."""
    changes = note["changes"]
    count = len(changes) // 2 if note["kind"] == "embedded_quotes" else 0
    start, end = note["body_start"], note["body_end"]
    for split in product((False, True), repeat=count):
        result = text
        for offset, stop, new in reversed(_splices(changes, split)):
            result = result[:offset] + new + result[stop:]
        body = result[start : end + len(result) - len(text)]
        if not any(split) and sha256(body.encode()).hexdigest() != note["body_sha256"]:
            raise ValueError("punctuation replay mismatch")
        report, status = holmes_io.diagnosis_block(body)
        if status != "complete" or not diagnosis_draft._v4(report):
            continue
        decoded, final = holmes_io.diagnosis_block(result)
        if final == "complete" and not holmes_io._same_json(decoded, report):
            raise ValueError("different body")
        yield report, final == "complete"


def _lists(report):
    return {
        "unexplained": report["unexplained"],
        **{f"root_causes.{i}.evidence": root["evidence"] for i, root in enumerate(report["root_causes"])},
    }


def _constant(report):
    return {
        **report,
        "unexplained": [],
        "root_causes": [{**root, "evidence": []} for root in report["root_causes"]],
    }


def summarize(text):
    """Return only schema coordinates, count ranges and whole-answer acceptance counts."""
    try:
        note = diagnosis_draft.suggest(text)
        if not note:
            return None
        variants = list(_readings(text, note))
        first = variants[0][0]
        fixed = _constant(first)
        if any(not holmes_io._same_json(fixed, _constant(v)) for v, _ in variants):
            return None
        groups = [_lists(v) for v, _ in variants]
        differing = []
        for key, items in groups[0].items():
            if any(group[key] != items for group in groups[1:]):
                sizes = [len(group[key]) for group in groups]
                differing.append({"field": key, "min_items": min(sizes), "max_items": max(sizes)})
        return {
            "bodies": len(variants),
            "whole_answers": sum(ok for _, ok in variants),
            "varying_lists": differing,
        }
    except (TypeError, ValueError, OverflowError, RecursionError, IndexError, KeyError):
        return None
