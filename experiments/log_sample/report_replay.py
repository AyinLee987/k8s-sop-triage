"""Recheck whole synthetic reports under an explicit presentation budget and common source vetoes."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from experiments.log_sample import report_cases
from triage import (
    holmes_io,
    log_coverage,
    log_excerpt,
    log_guide,
    retained_requests,
    trajectory,
    visible_claims,
    visible_failures,
    wording,
)

TAIL, CAP = 10, 4096
MODES = ("tail", "previous", "novel", "guide", "full")
_FIELD = "not_causes.0.why"
_LANGUAGE = {
    "http_500": "所示前端日志中至少有一笔请求返回 HTTP 500",
    "http_5xx": "所示前端日志中至少有一笔请求返回 HTTP 5xx",
    "paired_errors": "所示前端日志中至少有一笔请求同时出现错误日志和 HTTP 5xx 完成记录",
}


def _require(ok):
    if not ok:
        raise ValueError("invalid report trial")


@dataclass(frozen=True, slots=True)
class Display:
    first: frozenset
    extra: frozenset
    size: int


@dataclass(frozen=True, slots=True)
class Edit:
    call: int
    lines: tuple
    text: str


def _size(lines, keys):
    return len("\n".join(f"[p{p + 1} l{i + 1}] {lines[p][i]}" for p, i in sorted(keys)).encode("utf8"))


def _guide(raw, rows, lines, first, *, include_status=False):
    # Freeze the original grouped arm, before status-only supplements.
    result = log_guide.locate(raw, include_status=include_status, include_conflicts=False)
    if result is None:
        return set()
    note, pointers = result
    positions = set()
    by_call = {row["call"]: p for p, row in enumerate(rows)}
    for group, values in zip(note["entries"], pointers, strict=True):
        p = by_call[group["call"]]
        for pos, text in zip(group["lines"], values, strict=True):
            point = (p, pos - 1)
            _require(lines[p][pos - 1] == text and (point in first) == (pos in group["first"]))
            if point not in first:
                _require(point not in positions)
                positions.add(point)
    _require(len(positions) == note["extra"] and _size(lines, positions) == note["bytes"])
    return positions


def _displays(raw, rows, bodies):
    lines = [s.splitlines() for s in bodies]
    first = frozenset(
        (p, i) for p, page in enumerate(lines) for i in range(max(0, len(page) - TAIL), len(page))
    )
    hidden = {(p, i) for p, page in enumerate(lines) for i in range(len(page) - TAIL)}
    # Traverse the preceding rows one depth at a time. Skip a source once
    # the next whole row would not fit, preserving a contiguous prefix.
    previous = set()
    closed = set()
    for depth in range(1, 2 * TAIL + 1):
        for p, page in enumerate(lines):
            key = p, len(page) - TAIL - depth
            if p in closed or key not in hidden or len(previous) == 2 * TAIL:
                continue
            if _size(lines, previous | {key}) <= CAP:
                previous.add(key)
            else:
                closed.add(p)
    novel = log_excerpt.select(bodies, TAIL, mode="novel", byte_cap=CAP)
    _require(len(novel.extract(bodies).encode("utf8")) == _size(lines, novel.indexes))
    options = {
        "tail": set(),
        "previous": previous,
        "novel": set(novel.indexes),
        "guide": _guide(raw, rows, lines, first),
        "full": hidden,
    }
    result = {}
    for mode, extra in options.items():
        size = _size(lines, extra)
        _require(extra <= hidden and (mode == "full" or (size <= CAP and len(extra) <= 2 * TAIL)))
        result[mode] = Display(first, frozenset(extra), size)
    return result


def _bounded(claim, pods, rows, requests, view):
    target = visible_claims.frontend_target(claim["object"])
    span = visible_claims.denial(claim["why"])
    if not target or not span:
        return None
    measure = span["measure"]
    selected = view.first | view.extra
    for item in requests:
        page = item.page
        if target["pod"] and pods[page] != target["pod"]:
            continue
        done = [i + 1 for i in item.done if (page, i) in selected]
        if not done or item.status < 500 or (measure == "http_500" and item.status != 500):
            continue
        proof = [min(done)]
        if measure == "paired_errors":
            errors = [i + 1 for i in item.error if (page, i) in selected]
            if not errors:
                continue
            proof.append(min(errors))
        text = claim["why"]
        revised = text[: span["start"]] + _LANGUAGE[measure] + "，与本次故障的关系待核实" + text[span["end"] :]
        return Edit(rows[page]["call"], tuple(sorted(proof)), revised)
    return None


def _full(raw):
    trace = trajectory.review(raw)
    coverage = log_coverage.inspect(raw, trace)
    plan = wording.plan(raw, trace, None, coverage, None)
    if not plan:
        return None
    preview = wording.preview(raw, plan)
    (edit,) = plan["edits"]
    (field,) = preview["fields"]
    _require(edit["code"] == "visible_log_conflict" and field["field"] == edit["field"] == _FIELD)
    (item,) = (v for v in coverage["items"] if v["claim"] == "not_causes.0")
    fact = item["counterexample"]
    _require(edit["calls"] == [fact["call"]] and edit["citation"] == visible_failures.location(fact))
    positions = tuple(sorted(fact[k] for k in ("completion_line", "error_line") if k in fact))
    return Edit(fact["call"], positions, field["after"])


def _validate_revision(raw, report, edit, rows, view):
    """Round trip the entire report and recheck citation visibility. Do not update the source."""
    if not edit:
        return
    (p,) = (p for p, row in enumerate(rows) if row["call"] == edit.call)
    _require(all((p, n - 1) in view.first | view.extra for n in edit.lines))
    revised = deepcopy(report)
    _require(edit.text != report["not_causes"][0]["why"])
    revised["not_causes"][0]["why"] = edit.text
    text = json.dumps(revised, ensure_ascii=False, allow_nan=False)
    copy = {
        **raw,
        "result": text,
        "messages": [*raw["messages"][:-1], {**raw["messages"][-1], "content": text}],
    }
    checked = trajectory.parse_report(copy)
    _require(holmes_io._same_json(checked, revised))
    checked["not_causes"][0]["why"] = report["not_causes"][0]["why"]
    _require(holmes_io._same_json(checked, report))


def evaluate(raw):
    """The immutable answer table and the case name are not available here."""
    original = deepcopy(raw)
    report = trajectory.parse_report(raw)
    _require(report and report.get("not_causes"))
    rows, bodies, requests = retained_requests.inspect(raw)
    pods = [raw["tool_calls"][row["call"] - 1]["result"]["params"]["pod_name"] for row in rows]
    displays = _displays(raw, rows, bodies)
    results = {}
    for mode in MODES:
        view = displays[mode]
        edit = _full(raw) if mode == "full" else _bounded(report["not_causes"][0], pods, rows, requests, view)
        _validate_revision(raw, report, edit, rows, view)
        results[mode] = (view, edit)
    _require(holmes_io._same_json(raw, original))
    return results


def audit():
    bank = report_cases.cases()
    _require(len(bank) == 100 and len({c.key for c in bank}) == 100)
    pending = [evaluate(c.raw) for c in bank]
    scores = {}
    for mode in MODES:
        stats = Counter()
        verdicts = []
        for case, result in zip(bank, pending, strict=True):
            view, edit = result[mode]
            stats["extra_bytes"] += view.size
            stats["extra_lines"] += len(view.extra)
            stats["proposed"] += int(bool(edit))
            valid = bool(edit and (edit.call, edit.lines) in case.witness)
            if case.expected is None:
                stats["unsupported"] += 1
                stats["unsupported_edits"] += int(bool(edit))
                verdicts.append(None)
            elif case.expected:
                stats["revised"] += int(valid)
                stats["missed"] += int(not edit)
                stats["wrong_reference"] += int(bool(edit and not valid))
                verdicts.append(valid)
            else:
                stats["unchanged"] += int(not edit)
                stats["false_edits"] += int(bool(edit))
                verdicts.append(not edit)
            if case.expected is not None and edit and mode != "full":
                _require("至少有一笔" in edit.text)
        # Each matched world has the same claim, sources, initial tail and call order.
        for offset in range(0, len(bank), 10):
            for i in range(offset, offset + 5):
                left, right = bank[i], bank[i + 5]
                if left.expected is None or right.expected is None or left.expected == right.expected:
                    continue
                stats["opposites"] += 1
                stats["both_correct"] += int(verdicts[i] and verdicts[i + 5])
        scores[mode] = stats
    return {"version": 1, "tail": TAIL, "cap": CAP, "cases": len(bank), "scores": scores}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    data = audit()
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(data, stream, sort_keys=True, indent=2)
        stream.write("\n")
    print(json.dumps(data))


if __name__ == "__main__":
    main()
