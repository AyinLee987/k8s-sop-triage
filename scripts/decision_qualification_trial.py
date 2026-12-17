"""Withhold one visible line or one reply at a time on the fixed learning set.

Never execute a query or edit an input file. Counts concern dependence of the
local wording preview on the supplied messages, not the cause of an incident.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter

from scripts import trajectory_cost
from triage import (
    cart_request_review,
    decision_qualification,
    decision_scope,
    grading_feedback,
    holmes_io,
    tool_coach,
)

_MASK = "[withheld for local comparison]"


def _require(ok):
    if not ok:
        raise ValueError("invalid sensitivity trial")


def _lines(request, reply):
    """Preserve the real envelope, every other position and the original footer."""
    params, _, text, counts = cart_request_review._page(request, reply)
    lines = text.splitlines(keepends=True)
    _require(len(lines) == counts["shown"] and text and _MASK not in text)
    content = reply["content"]
    endings = [e for e in ("\n", "\r\n") if content.count(text.replace("\n", e)) == 1]
    _require(endings and (len(endings) == 1 or "\n" not in text))
    end = endings[0]
    left, _, right = content.partition(text.replace("\n", end))
    for i, line in enumerate(lines):
        modified = lines.copy()
        modified[i] = _MASK + ("\n" if line.endswith("\n") else "")
        hidden = "".join(modified)
        current = {**reply, "content": left + hidden.replace("\n", end) + right}
        check = cart_request_review._page(request, current)
        _require(check and check[0] == params and check[2] == hidden and holmes_io._same_json(check[3], counts))
        yield i + 1, current


def _compare(history, pending, prompt, baseline):
    proposal = decision_qualification.preview(history, pending, prompt=prompt)
    if not proposal:
        return "held"
    if holmes_io._same_json(proposal.summary, baseline.summary) and holmes_io._same_json(
        proposal.report, baseline.report
    ):
        return "unchanged"
    return "different"


def _measure(history, pending, prompt, baseline):
    note = decision_scope.review(history, pending)
    source = note["source"]
    stats = Counter(answers=1)
    targets = set(source["completion_lines"])
    if "error_line" in source:
        targets.add(source["error_line"])
    indices = [i for i, m in enumerate(history) if m["role"] == "tool"]
    index = indices[source["returned"] - 1]
    pos, request, reply = tool_coach._arrivals(history, latest_only=False)[source["issued"] - 1]
    _require(pos["issued"] == source["issued"] and reply is history[index])
    for i in indices:
        changed = history.copy()
        changed[i] = {**changed[i], "content": _MASK}
        outcome = _compare(changed, pending, prompt, baseline)
        stats[("source_reply_" if i == index else "other_reply_") + outcome] += 1
    seen = set()
    for number, hidden in _lines(request, reply):
        seen.add(number)
        changed = history.copy()
        changed[index] = hidden
        outcome = _compare(changed, pending, prompt, baseline)
        stats[("cited_line_" if number in targets else "other_line_") + outcome] += 1
    _require(targets <= seen and len(seen) == source["shown"])
    return stats


def collect():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    by_kind = {}
    screened = 0
    for path in paths:
        record = holmes_io.read_response(path)
        _require(not grading_feedback.FIELDS.intersection(record))
        _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
        messages = holmes_io.evidence_history(record)
        history = messages[:-1]
        pending = {k: v for k, v in messages[-1].items() if k != "token_count"}
        prompt = record.get("prompt")
        screened += 1
        baseline = decision_qualification.preview(history, pending, prompt=prompt)
        if baseline:
            counts = _measure(history, pending, prompt, baseline)
            by_kind.setdefault(baseline.summary["kind"], Counter()).update(counts)
    return {"version": 1, "screened": screened, "by_kind": by_kind}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.parse_args(argv)
    try:
        data = collect()
    except Exception:  # noqa: BLE001 - private log contents and paths must not escape
        parser.exit(2, "Could not verify the local sensitivity trial.\n")
    print(json.dumps(data, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
