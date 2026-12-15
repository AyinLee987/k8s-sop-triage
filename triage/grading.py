"""Structural checks shared by the blind graders and the offline review audit."""

import re


def question(run):
    """A blind suffix is an Excel-style column, independent of the repeat number."""
    match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]*)-[A-Z]+", run) if isinstance(run, str) else None
    if not match:
        raise ValueError("invalid blind run code")
    return match[1]


def _cause_ids(ids, sid):
    if not isinstance(ids, list) or not ids or not all(isinstance(v, str) for v in ids):
        raise ValueError("missing cause identifiers")
    expected = {f"{sid}#{i}" for i in range(1, len(ids) + 1)}
    if set(ids) != expected:
        raise ValueError("duplicate, non-contiguous or unrelated cause identifiers")
    return expected


def validate_causes(grades, key):
    """Require exactly one complete set of cause IDs per blind run, in any order.

    Old packets lack cause_ids. Agreement across repeats alone cannot detect a
    final cause omitted consistently by every grader on every repeat.
    """
    if not isinstance(grades, list) or not grades or not isinstance(key, dict) or len(grades) != len(key):
        raise ValueError("incomplete blind packet")
    seen, by_question = set(), {}
    for row in grades:
        code = row.get("run") if isinstance(row, dict) else None
        sid = question(code)
        link = key.get(code)
        if code in seen or not isinstance(link, dict):
            raise ValueError("duplicate or unmatched blind run")
        seen.add(code)
        causes = row.get("causes")
        if not isinstance(causes, list) or not all(isinstance(c, dict) for c in causes):
            raise ValueError("invalid cause list")
        ids = _cause_ids([c.get("cause") for c in causes], sid)
        if "cause_ids" in link and _cause_ids(link["cause_ids"], sid) != ids:
            raise ValueError("incomplete cause coverage against manifest")
        if by_question.setdefault(sid, ids) != ids:
            raise ValueError("inconsistent cause coverage across repeats")
