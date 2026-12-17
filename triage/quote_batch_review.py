"""Review an exact set of replies from one trusted, freshly bound local probe.

No anonymous key is global. The caller restricts a batch to one source page
and one active collector. Matching visible IDs cannot establish this scope.
"""

from __future__ import annotations

from dataclasses import dataclass

from triage import quote_inquiry, quote_outcome, visible_failures


@dataclass(frozen=True, slots=True)
class Finding:
    error_line: int
    completion_line: int
    registered: str | None
    reach: str
    events: tuple[str, ...]
    recoveries: tuple[str, ...]
    terminal: str


def _review(targets, result):
    if type(targets) is not tuple or not 1 <= len(targets) <= 64:
        return None
    if type(result) is not dict or result.keys() != {"rows"} or type(result["rows"]) is not list:
        return None
    if len(result["rows"]) != len(targets):
        return None
    by_id = {}
    for row in result["rows"]:
        if type(row) is not dict or type(row["request"]) is not str or row["request"] in by_id:
            return None
        by_id[row["request"]] = row
    cited = set()
    findings = []
    for target in targets:
        if type(target) is not quote_inquiry.Target or type(target.request) is not str:
            return None
        if not visible_failures._ID.fullmatch(target.request):
            return None
        e, d = target.error_line, target.completion_line
        if type(e) is not int or type(d) is not int or not 0 < e < d or e in cited or d in cited:
            return None
        cited.update((e, d))
        row = by_id.pop(target.request)
        view = quote_inquiry.observations(target, {"all": row})
        note = quote_outcome.inspect(view)
        if note is None:
            return None
        findings.append(
            Finding(
                e,
                d,
                note["registered"],
                note["reach"],
                tuple(note["events"]),
                tuple(note["recoveries"]),
                note["terminal"],
            )
        )
    return tuple(findings)


def review(targets, result):
    """Never broadcast a first reply to the rest or accept a partial batch."""
    try:
        return _review(targets, result)
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return None
