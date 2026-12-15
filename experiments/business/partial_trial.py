"""Loss and substitution trials on in-memory copies of the same HTTP batch.

Mutations and the session oracle are evaluator-only. No additional user,
request or model call is made. A recheck means ONE archived source page
for this batch, with all its rows. An archive may itself be incomplete.
"""

from __future__ import annotations

from collections import Counter
from itertools import combinations

from triage import http_check, http_partial, http_recovery

_SOURCES = ("spans", "frontend", "receipts")
_TASK_COUNTS = "correct wrong unscoped gap conflict unresolved"
_LOSS = _TASK_COUNTS + (
    " cases strict_batches held_batches premature_reports refetches rows_reread"
    " recovered_batches also_pass_with_same_incomplete_copy"
)
_SWAPS = (
    _TASK_COUNTS
    + " cases strict_batches held_batches wrong_when_strict_stopped wrong_after_gate new_wrong_after_gate"
)
_MIXED = (
    "cases strict_batches early_reports read wrong_if_reported_early new_wrong_if_reported_early"
    " intact_archive_batches same_swaps_batches new_batches_after_replay"
)


def _export(counts, fields):
    # A zero denominator or an event that never occurred must not make a
    # field disappear. Keep accidental new counters visible in tests.
    expected = fields.split()
    if set(counts).difference(expected):
        raise ValueError("unexpected trial counter")
    return {key: counts[key] for key in expected}


def _score(tasks, pages, truth):
    """Score every retained request against held-out per-session server keys."""
    try:
        results = http_partial.review(tasks, **pages)
    except ValueError:
        return None, Counter(unscoped=len(tasks))
    counts = Counter()
    for verdict, answer in zip(results, truth, strict=True):
        if verdict.state != "consistent":
            counts[verdict.state] += 1
            continue
        assigned = tuple(
            (pages["spans"][i]["span_id"], hop)
            for step in verdict.requests
            for i, hop in zip(step.indices, step.server, strict=True)
        )
        counts["correct" if answer == assigned else "wrong"] += 1
    return results, counts


def _strict(tasks, pages):
    try:
        http_check.verify(tasks, **pages)
        return True
    except ValueError:
        return False


def _drop(pages, span, receipt, missing):
    altered = pages.copy()
    if "spans" in missing:
        altered["spans"] = [s for s in pages["spans"] if s["span_id"] != span]
    if "frontend" in missing:
        altered["frontend"] = [r for r in pages["frontend"] if r[0] != span]
    if "receipts" in missing:
        altered["receipts"] = [
            [[k for k in keys if k != receipt] for keys in task] for task in pages["receipts"]
        ]
    return altered


def _loss(tasks, pages, truth):
    # Drop the same hop in one, two or all three projections. Keep each
    # top-level client event intact, including its terminal status.
    result = {}
    for n in (1, 2, 3):
        for missing in combinations(_SOURCES, n):
            totals = Counter()
            for span, receipt, _ in pages["frontend"]:
                observed = _drop(pages, span, receipt, missing)
                _, counts = _score(tasks, observed, truth)
                totals.update(counts)
                totals["cases"] += 1
                totals["strict_batches"] += int(_strict(tasks, observed))
                proposal = http_recovery.investigate(tasks, **observed)
                totals["held_batches"] += int(proposal.state == "hold")
                totals["premature_reports"] += len(proposal.observations)
                if not proposal.next_source:
                    continue
                source = proposal.next_source
                decision = http_recovery.investigate(tasks, **observed, reread=pages.__getitem__)
                if decision.read != source:
                    raise ValueError("source choice changed during recovery")
                totals["refetches"] += 1
                # No oracle hint in the choice above. Simulate the cost of
                # asking for the whole selected channel again, even if wrong.
                fresh = pages[source]
                totals["rows_reread"] += (
                    sum(len(keys) for task in fresh for keys in task) if source == "receipts" else len(fresh)
                )
                after = observed | {source: fresh}
                _, checked = _score(tasks, after, truth)
                if decision.state == "aligned" and checked["correct"] == len(tasks) and _strict(tasks, after):
                    totals["recovered_batches"] += 1
                stale = http_recovery.investigate(tasks, **observed, reread=observed.__getitem__)
                totals["also_pass_with_same_incomplete_copy"] += int(stale.state == "aligned")
            result["+".join(missing)] = _export(totals, _LOSS)
    return result


def _swaps(tasks, pages, truth):
    # The original server key and the held-out session ownership do not
    # change. The projected client parent and/or receipt may be reassigned.
    spans = pages["spans"]
    positions = [
        i for i, s in enumerate(spans) if (s["method"], s["route"], s["code"]) == ("GET", "/cart", 500)
    ]
    by_id = {span: key for span, key, _ in pages["frontend"]}
    owners = {(r["trace_id"], r["parent_span_id"]): r["method"] for task in tasks for r in task}
    report = {}
    for i, j in combinations(positions, 2):
        a, b = spans[i], spans[j]
        labels = ("trace_id", "parent_span_id")
        first, second = [tuple(s[k] for k in labels) for s in (a, b)]
        origin = "same" if owners[first] == owners[second] else "different"
        modified = spans.copy()
        modified[i] = {**a, **dict(zip(labels, second))}
        modified[j] = {**b, **dict(zip(labels, first))}
        x, y = by_id[a["span_id"]], by_id[b["span_id"]]
        exchange = {x: y, y: x}
        swapped = [[[exchange.get(k, k) for k in step] for step in group] for group in pages["receipts"]]
        for name, values in (
            ("spans", {"spans": modified}),
            ("receipts", {"receipts": swapped}),
            ("both", {"spans": modified, "receipts": swapped}),
        ):
            totals = report.setdefault(name + "_" + origin, Counter())
            changed = pages | values
            full = _strict(tasks, changed)
            _, counts = _score(tasks, changed, truth)
            totals["cases"] += 1
            totals["strict_batches"] += int(full)
            totals.update(counts)
            if not full:
                totals["wrong_when_strict_stopped"] += counts["wrong"]
            proposal = http_recovery.investigate(tasks, **changed)
            held = proposal.state == "hold"
            totals["held_batches"] += int(held)
            totals["wrong_after_gate"] += 0 if held else counts["wrong"]
            totals["new_wrong_after_gate"] += 0 if held or full else counts["wrong"]
            if name == "both":
                mixed = report.setdefault("mixed_" + origin, Counter())
                for deleted in (i, j):
                    partial = changed | {"spans": modified[:deleted] + modified[deleted + 1 :]}
                    proposals, c = _score(tasks, partial, truth)
                    mixed["cases"] += 1
                    mixed["strict_batches"] += int(_strict(tasks, partial))
                    if proposals is not None and all(r.state in ("consistent", "gap") for r in proposals):
                        mixed["wrong_if_reported_early"] += c["wrong"]
                        if not full:
                            mixed["new_wrong_if_reported_early"] += c["wrong"]
                    preview = http_recovery.investigate(tasks, **partial)
                    mixed["early_reports"] += len(preview.observations)
                    # One archive has the same swaps but no dropped row. An
                    # independent intact archive may contradict the visible copy.
                    replay = http_recovery.investigate(tasks, **partial, reread=changed.__getitem__)
                    intact = http_recovery.investigate(tasks, **partial, reread=pages.__getitem__)
                    mixed["read"] += int(replay.read is not None)
                    mixed["intact_archive_batches"] += int(intact.state == "aligned")
                    mixed["same_swaps_batches"] += int(replay.state == "aligned")
                    if not full:
                        mixed["new_batches_after_replay"] += int(replay.state == "aligned")
    return {k: _export(v, _MIXED if k.startswith("mixed_") else _SWAPS) for k, v in sorted(report.items())}


def evaluate(tasks, spans, receipts, frontend, truth):
    pages = {"spans": spans, "receipts": receipts, "frontend": frontend}
    _, counts = _score(tasks, pages, truth)
    if counts["correct"] != len(tasks) or not _strict(tasks, pages):
        raise ValueError("partial trials require a verified baseline")
    return {"loss": _loss(tasks, pages, truth), "swaps": _swaps(tasks, pages, truth)}
