"""Choose one second view from privately retained, verified single-container pages.

Only message shapes, never business-signal labels, are used for ranking.
The index identifies the original page, including small pages with no overflow.
"""

from __future__ import annotations

from dataclasses import dataclass

from triage import log_preview, log_second_page


@dataclass(frozen=True, repr=False)
class Candidate:
    index: int
    page: log_second_page.Page
    new_shapes: int
    important_shapes: int


def _profiles(lines):
    return {log_preview._profile(line)[:2] for line in lines}


def candidates(bodies, n, *, byte_cap):
    """Do not treat a type already on another first view as a discovery."""
    if (
        type(n) is not int
        or n < 1
        or type(byte_cap) is not int
        or byte_cap < 0
        or not isinstance(bodies, (tuple, list))
    ):
        raise ValueError("invalid investigation inputs")
    seen = set()
    options = []
    for index, body in enumerate(bodies):
        if type(body) is not str or not body or len(body) > log_second_page.MAX_BYTES:
            raise ValueError("invalid retained page")
        lines = body.splitlines()
        if len(lines) <= n:
            log_second_page._digest(body)
            if (
                len(lines) > log_second_page.MAX_LINES
                or not all(s.strip() for s in lines)
                or log_preview.clipped(body)
                or log_preview.FOOTER.search(body)
            ):
                raise ValueError("invalid retained page")
        else:
            page = log_second_page.plan(body, n, "diverse", byte_cap=byte_cap)
            options.append((index, page, _profiles(lines[i] for i in page.indexes)))
        seen.update(_profiles(lines[-n:]))
    result = []
    for index, page, shapes in options:
        novel = shapes - seen
        result.append(Candidate(index, page, len(novel), sum(important for important, _ in novel)))
    return tuple(result)


def preferred(options):
    """Preserve all ties on important and then total new shapes. Spend nothing on empty outputs."""
    rows = [row for row in options if row.page.indexes]
    if not rows:
        return ()

    def score(row):
        return row.important_shapes, row.new_shapes

    best = max(map(score, rows))
    return tuple(row for row in rows if score(row) == best)
