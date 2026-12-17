"""Intentional wrong-reader control under identical anonymized quote aliases.

Only the controlled panels are eligible. Never use this wiring for diagnosis.
"""

from __future__ import annotations

from collections import Counter

from experiments.business import quote_batch
from scripts import (
    quote_batch_trial,
    quote_grouped_trial,
    quote_inquiry_trial,
    quote_probe_dispatch,
    quote_report_trial,
)
from triage import holmes_io, quote_statement


def _require(ok):
    if not ok:
        raise ValueError("invalid quote swap trial")


def _run(api, logs, frontend, provider, grouped):
    return quote_grouped_trial._dispatch(
        quote_probe_dispatch.BatchSession(api, logs, frontend["lines"]),
        quote_batch_trial._reader(provider),
        grouped,
    )


def _changes(source, foreign):
    result = Counter(same_verdict_and_edit=0, wrong_confirmation=0, wrong_edit=0, other_witness=0)
    for own, borrowed in zip(source, foreign, strict=True):
        _require(own.claim == borrowed.claim and own.total == borrowed.total)
        _require({own.state, borrowed.state} <= {"counterexample", "confirmed"})
        if own.state != borrowed.state:
            result["wrong_confirmation" if borrowed.state == "confirmed" else "wrong_edit"] += 1
        elif own.replacement != borrowed.replacement:
            _require(own.state == "counterexample")
            result["other_witness"] += 1
        else:
            result["same_verdict_and_edit"] += 1
    return result


def _trial(api, logs, panels, grouped):
    baseline = [_run(api, logs, p, p, grouped) for p in panels]
    summary = Counter(swaps=0, identical_replies=0, unchanged_decisions=0, checks=0)
    for i, a in enumerate(panels):
        n = len(a["observations"])
        # Verify the matched arm against the fixture labels independently.
        for decision in baseline[i][5]:
            bad = any(decision.claim in quote_report_trial._FALSE[r["case"]] for r in a["observations"])
            _require(decision.state == ("counterexample" if bad else "confirmed"))
        for j, b in enumerate(panels):
            if i == j or len(b["observations"]) != n:
                continue
            _require(a["lines"] == b["lines"])
            borrowed = _run(api, logs, a, b, grouped)
            # Both tool requests, IDs, and the frontend result are invariant.
            _require(holmes_io._same_json(list(baseline[i][:2]), list(borrowed[:2])))
            # A dispatch with a wrong provider looks just like its owner's.
            _require(holmes_io._same_json(list(baseline[j][:3]), list(borrowed[:3])))
            _require(borrowed[3:] == baseline[j][3:])
            same = holmes_io._same_json(baseline[i][2], borrowed[2])
            changes = _changes(baseline[i][5], borrowed[5])
            _require(same == (a["observations"] == b["observations"]))
            summary.update(
                swaps=1,
                identical_replies=int(same),
                checks=len(quote_statement.CLAIMS),
                unchanged_decisions=int(baseline[i][5] == borrowed[5]),
            )
            summary.update(changes)
    return dict(summary)


def measure(api, logs, panels):
    quote_batch._validate(panels)
    formats = {name: _trial(api, logs, panels, name == "grouped") for name in ("plain", "grouped")}
    _require(formats["plain"] == formats["grouped"])
    calls = sum(stats["swaps"] + len(panels) for stats in formats.values())
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {"dispatches": {"frontend": calls, "probes": calls}, "formats": formats}


def run(source, logs_source, frontend, repeats=1):
    return quote_inquiry_trial._repeat(source, logs_source, frontend, repeats, quote_batch.capture, measure)


def main(argv=None):
    quote_inquiry_trial._main(argv, __doc__, run)


if __name__ == "__main__":
    main()
