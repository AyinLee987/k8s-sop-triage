"""Synthetic ablation of full-page vetoes after freezing each presentation.

This compares two readers of an already chosen screen. The selectors themselves
can inspect hidden rows, including cross-page conflicts in the case of guide.
A projected reader is an experimental control, never a source authenticator.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from experiments.log_sample import report_cases
from experiments.log_sample import report_replay as replay
from triage import (
    log_excerpt,
    log_pages,
    retained_requests,
    trajectory,
    visible_failures,
)

SELECTION = {
    "tail": "fixed_tail",
    "previous": "contiguous_until_cap",
    "single": "full_page_profiles",
    "novel": "full_page_profiles",
    "guide": "full_page_requests_and_profiles",
}


@dataclass(frozen=True, slots=True, repr=False)
class Page:
    call: int
    arguments: str
    rows: tuple[tuple[int, str], ...]  # one-based source line and displayed text


@dataclass(frozen=True, slots=True, repr=False)
class Screen:
    report: str
    pages: tuple[Page, ...]
    view: replay.Display


@dataclass(frozen=True, slots=True)
class _Witness:
    page: int
    status: int
    done: tuple
    error: tuple


@dataclass(frozen=True, slots=True, repr=False)
class Trial:
    screen: Screen
    visible: replay.Edit | None
    guarded: replay.Edit | None


def _require(ok):
    if not ok:
        raise ValueError("invalid report visibility trial")


def _visible(screen):
    """Only the rendered inputs enter this reader. No source digests, IDs from the index or answer key."""
    facts, identities, conflicts = {}, {}, set()
    pages, pods, rows = [], [], []
    for p, page in enumerate(screen.pages):
        params = json.loads(page.arguments)
        pod = params["pod_name"]
        pods.append(pod)
        rows.append({"call": page.call})
        body = "\n".join(text for _, text in page.rows)
        # Even a visible out-of-scope row may veto a conflicting identity.
        found = visible_failures._collect(body, pod, pod, identities, facts, conflicts, check_start=True)
        if log_pages._frontend_scope(body, params) and visible_failures._single_origin(body, params):
            pages.append((p, found))

    witnesses = []
    for p, found in pages:
        # Pair only inside this one page. Translate local offsets back through
        # the display map, including gaps and a possibly reversed archive.
        source = screen.pages[p].rows
        for item in visible_failures._observations(found, facts, conflicts):
            done = (source[item.completion_line - 1][0] - 1,)
            error = () if item.error_line is None else (source[item.error_line - 1][0] - 1,)
            witnesses.append(_Witness(p, item.status, done, error))
    claim = json.loads(screen.report)["not_causes"][0]
    return replay._bounded(claim, pods, rows, witnesses, screen.view)


def _evaluate(raw):
    """Freeze the selectors first. Let the complete index veto but never add or replace a citation."""
    report = trajectory.parse_report(raw)
    rows, bodies, requests = retained_requests.inspect(raw)
    lines = [b.splitlines() for b in bodies]
    params = [raw["tool_calls"][r["call"] - 1]["result"]["params"] for r in rows]
    pods = [v["pod_name"] for v in params]
    views = replay._displays(raw, rows, bodies)
    single = log_excerpt.select(bodies, replay.TAIL, byte_cap=replay.CAP, mode="single")
    _require(len(single.extract(bodies).encode()) == single.bytes <= replay.CAP)
    views["single"] = replay.Display(views["tail"].first, frozenset(single.indexes), single.bytes)

    trials = {}
    for mode in SELECTION:
        view = views[mode]
        selected = view.first | view.extra
        _require(not view.first & view.extra and len(view.extra) <= 2 * replay.TAIL)
        _require(replay._size(lines, view.extra) == view.size <= replay.CAP)
        pages = []
        for p, row in enumerate(rows):
            shown = tuple((i + 1, text) for i, text in enumerate(lines[p]) if (p, i) in selected)
            pages.append(Page(row["call"], json.dumps(params[p], sort_keys=True), shown))
        _require(sum(len(page.rows) for page in pages) == len(selected))
        screen = Screen(raw["result"], tuple(pages), view)
        visible = _visible(screen)
        guarded = replay._bounded(report["not_causes"][0], pods, rows, requests, view)
        _require(guarded is None or guarded == visible)
        replay._validate_revision(raw, report, visible, rows, view)
        trials[mode] = Trial(screen, visible, guarded)
    return trials


def _probes():
    """One source pair, three statements. Only page two line five changes by one character."""
    error, done = report_cases._pair("req-a")
    ok = {**done, "http.resp.status": 200}
    other = {**ok, "http.req.id": "req-x"}
    for claim, why in report_cases._CLAIMS[:3]:
        proof = (36, 37) if claim == "paired_errors" else (37,)
        for key, middle in (("control", other), ("conflict", ok)):
            raw = report_cases._record(
                {36: error, 37: done}, {1: other, 5: middle, 30: other}, why, specific=False, reverse=False
            )
            valid = key == "control"
            yield report_cases.Case(f"{key}.{claim}", raw, valid, ((1, proof),) if valid else ())


def _score(pairs, reader):
    counts = Counter()
    for case, trial in pairs:
        edit = getattr(trial, reader)
        valid = bool(edit and (edit.call, edit.lines) in case.witness)
        counts["proposed"] += int(bool(edit))
        counts["valid_citations"] += int(valid)
        counts["invalid_citations"] += int(bool(edit) and not valid)
        counts["revised"] += int(case.expected is True and valid)
        counts["missed"] += int(case.expected is True and not edit)
        counts["wrong_reference"] += int(case.expected is True and bool(edit) and not valid)
        counts["false_edits"] += int(case.expected is False and bool(edit))
        counts["unchanged"] += int(case.expected is False and not edit)
        counts["unsupported_edits"] += int(case.expected is None and bool(edit))
    return dict(counts)


def _ambiguity(pairs):
    """Empirical minimum errors for compulsory binary edits. Unsupported cases have no binary label."""
    groups = defaultdict(list)
    for case, trial in pairs:
        if case.expected is not None:
            groups[trial.screen].append((case.expected, trial.visible, trial.guarded))
    _require(all(len({v for _, v, _ in group}) == 1 for group in groups.values()))
    mixed = [group for group in groups.values() if len({y for y, _, _ in group}) > 1]
    counts = [Counter(y for y, _, _ in group) for group in mixed]
    return {
        "distinct_inputs": len(groups),
        "mixed_inputs": len(mixed),
        "mixed_positive": sum(c[True] for c in counts),
        "mixed_negative": sum(c[False] for c in counts),
        "minimum_binary_errors": sum(min(c.values()) for c in counts),
        "guard_divergent_inputs": sum(len({bool(g) for _, _, g in group}) > 1 for group in groups.values()),
    }


def _audit(bank):
    trials = [_evaluate(case.raw) for case in bank]
    scores = {}
    for mode, selection in SELECTION.items():
        pairs = [(case, trial[mode]) for case, trial in zip(bank, trials, strict=True)]
        removed = [case for case, t in pairs if t.visible and not t.guarded]
        scores[mode] = {
            "selection": selection,
            "extra_bytes": sum(t.screen.view.size for _, t in pairs),
            "extra_lines": sum(len(t.screen.view.extra) for _, t in pairs),
            "visible": _score(pairs, "visible"),
            "guarded": _score(pairs, "guarded"),
            "veto": {
                "removed": len(removed),
                "removed_false_edits": sum(c.expected is False for c in removed),
                "removed_positive": sum(c.expected is True for c in removed),
                "added": sum(bool(t.guarded) and not t.visible for _, t in pairs),
                "replaced": sum(bool(t.guarded and t.visible) and t.guarded != t.visible for _, t in pairs),
            },
            "ambiguity": _ambiguity(pairs),
        }
    return {
        "cases": len(bank),
        "positive": sum(c.expected is True for c in bank),
        "negative": sum(c.expected is False for c in bank),
        "unsupported": sum(c.expected is None for c in bank),
        "scores": scores,
    }


def audit():
    bank = report_cases.cases()
    _require(len(bank) == len({c.key for c in bank}) == 100)
    return {
        "version": 1,
        "tail": replay.TAIL,
        "cap": replay.CAP,
        **_audit(bank),
        "probes": _audit(tuple(_probes())),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    data = audit()
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(data, stream, sort_keys=True, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
