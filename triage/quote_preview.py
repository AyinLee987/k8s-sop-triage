"""Read-only literal matches in a single, already parsed local report.

The surrounding text and the quote are private. Paths use JSON Pointer, indices
count Python Unicode code points. Unique location does not imply a valid edit.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Match:
    path: str
    start: int
    end: int
    before: str
    after: str
    old_field: str


@dataclass(frozen=True)
class Preview:
    version: str
    quote: str
    candidates: tuple[Match, ...]


def strings(report, path=""):
    if type(report) is str:
        yield path, report
    elif type(report) is dict:
        for key, value in report.items():
            if type(key) is not str:
                raise ValueError("expected string keys")
            part = key.replace("~", "~0").replace("/", "~1")
            yield from strings(value, path + "/" + part)
    elif type(report) is list:
        for i, value in enumerate(report):
            yield from strings(value, path + "/" + str(i))
    elif report is not None and type(report) not in (bool, int, float):
        raise ValueError("expected parsed JSON")


def fingerprint(value):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def preview(report, quote):
    """Offer every match, including overlaps. No default choice in a tie."""
    if type(report) is not dict or type(quote) is not str or not quote.strip():
        raise ValueError("expected report and nonempty literal")
    found = []
    for path, text in strings(report):
        start = text.find(quote)
        if start < 0:
            continue
        field = fingerprint(text)
        while start >= 0:
            end = start + len(quote)
            found.append(
                Match(
                    path,
                    start,
                    end,
                    text[max(0, start - 24) : start],
                    text[end : end + 24],
                    field,
                )
            )
            start = text.find(quote, start + 1)
    return Preview(fingerprint(report), quote, tuple(found))


def recheck(report, prior, *, path=None):
    """Only resolve a unique literal in an unchanged draft or specified field."""
    if type(prior) is not Preview or prior != preview(report, prior.quote):
        return None
    hits = [c for c in prior.candidates if path is None or c.path == path]
    return hits[0] if len(hits) == 1 else None


def faithful(prior, original, projected):
    """Require unchanged matching fields in a one-to-one excerpt projection.

    original is an ordered sequence of (pointer, original value) from the same
    document. Caller must first validate the version against the source report.
    A hidden extra occurrence in the original also disallows the binding.
    """
    if len(original) != len(projected):
        return False
    expected = {c.path: c.old_field for c in prior.candidates}
    seen = set()
    for (path, old), visible in zip(original, projected, strict=True):
        if prior.quote in old or prior.quote in visible:
            if old != visible or path in seen or expected.get(path) != fingerprint(old):
                return False
            seen.add(path)
    return bool(seen) and seen == set(expected)
