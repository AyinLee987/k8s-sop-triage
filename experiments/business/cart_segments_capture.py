"""Capture gated .NET AddItem calls in protocol milliseconds. All output is evaluator-private."""

from __future__ import annotations

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from triage.holmes_io import _same_json, parse_object

from . import cart_ordering, upstream

_PREFIX = b"CART_SEGMENTS="
# Request ID and independent expectations for caller, read, resumption and write. Never pass these,
# the request identifiers, or the complete capture to a query policy.
_SCHEDULE = (
    ("S01", 400, 0, 0, 0),
    ("S02", 0, 400, 0, 0),
    ("S03", 0, 0, 0, 400),
    ("S04", 200, 200, 0, 0),
    ("S05", 200, 0, 0, 200),
    ("S06", 0, 200, 0, 200),
    ("S07", 137, 263, 0, 0),
    ("S08", 0, 319, 0, 81),
    ("S09", 0, 0, 0, 0),
    ("G01", 0, 200, 200, 0),
    ("G02", 0, 0, 400, 0),
    ("G03", 0, 200, 100, 100),
)


def validate(payload: bytes) -> list[dict]:
    """Reject incomplete, reordered, untyped or inconsistent observations before returning any data."""
    lines = payload.splitlines()
    if len(lines) != 1 or not lines[0].startswith(_PREFIX):
        raise ValueError("missing cart segment protocol")
    data = parse_object(lines[0][len(_PREFIX) :])
    rows = data.get("rows")
    if set(data) != {"rows"} or type(rows) is not list or len(rows) != len(_SCHEDULE):
        raise ValueError("incomplete cart segments")
    for row, (request, caller, read, resume, write) in zip(rows, _SCHEDULE, strict=True):
        write_start = caller + read + resume
        stop = write_start + write
        expected = {
            "request": request,
            "outer": [0, stop],
            "caller": [0, caller],
            "store": [caller, stop],
            "read": [caller, caller + read],
            "write": [write_start, stop],
            "reads": 1,
            "writes": 1,
            "commits": 1,
            "before": 2,
            "after": 4,
            "sequence": "RW",
        }
        if not _same_json(row, expected):
            raise ValueError("inconsistent cart segment observation")
    return rows


def capture(source: Path) -> list[dict]:
    """Run only the pinned local source with cached .NET dependencies and an in-memory cache."""
    source = Path(source).resolve(strict=True)
    with TemporaryDirectory(prefix="boutique-cart-segments-") as folder:
        root = Path(folder).resolve() / "lab"
        upstream.copy_sources(root, source)
        shutil.copyfile(upstream.HERE / "overlay" / "CartSegments.cs", root / upstream.CART / "Program.cs")
        return validate(cart_ordering.run_checks(root))
