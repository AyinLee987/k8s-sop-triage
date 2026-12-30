"""R321. Align the two frozen R268 catalog citations to exact R320 body segments."""

from itertools import accumulate

from scripts import nic_workorder_score as old
from scripts import routing_text
from triage.holmes_io import json_fence

need = old.need


def _intervals(report, parts):
    """Use original Unicode offsets, including CRLF, indentation and repeated lines."""
    lines = list(accumulate(map(len, report.splitlines(keepends=True)), initial=0))
    spans = []
    cursor = 0
    for source, line, text in parts:
        need(source == 0 and 0 < line < len(lines) and text.strip() == text and text)
        start = report.find(text, cursor, lines[line])
        need(start >= lines[line - 1] and not report[cursor:start].strip())
        cursor = start + len(text)
        spans.append((start, cursor))
    return spans


def _quote(report, spans, fence, mark):
    claim = mark["scope"] if mark is not None else ["missing"]
    scope = claim[0]
    result = {"scope": scope, "hits": [], "tail": False}
    if scope in ("missing", "unverified", "absent"):
        need(claim == [scope])
        return result
    _, start, length = claim
    need(type(start) is int and type(length) is int and report is not None)
    end = start + length
    need(0 <= start < end <= len(report))
    quote = report[start:end]
    need(old.r.reason.span(report, quote, scope, old.r.STANCE) == claim)
    for i, (left, right) in enumerate(spans, 1):
        if start < right and end > left:
            need(report[max(left, start) : min(right, end)].strip())
            result["hits"].append(i)
    result["tail"] = fence.body_start <= start and end <= fence.body_end
    need(bool(result["hits"]) != result["tail"])
    return result


def _paper(case, report, marks):
    need(case in ("FL04", "FL09") and len(marks) == 2)
    parts, spans, fence = [], [], None
    if report is not None:
        parts = routing_text.segments(report, [])
        spans = _intervals(report, parts)
        fence = json_fence(report)
        need(fence is not None and not report[fence.end :].strip())
    else:
        need(marks == [None, None])
    flags = old.pair_flags(case == "FL04", marks)
    (stance,) = [f.removeprefix("stance_") for f in flags if f.startswith("stance_")]
    return {
        "case": case,
        "parts": parts,
        "stance": stance,
        "quotes": [_quote(report, spans, fence, mark) for mark in marks],
    }


def recover(root):
    """Private in-memory text for evaluation only. Do not publish this return value."""
    frozen = old.check()
    need(old.recover(root) == frozen)
    authors, reports = old.w.answers(root)
    trial = frozen["trial"]
    need(authors == trial["authors"])
    need(reports.keys() == {j for j, row in authors.items() if not row["issue"]})
    pairs = old.pairings(trial)
    return {
        j: _paper(k[:4], reports.get(j), pairs[j])
        for j, (k, _, _) in old.w.design().items()
    }
