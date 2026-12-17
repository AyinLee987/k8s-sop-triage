"""Verify rejection of mixed-capture evidence, including identical replies."""

from __future__ import annotations

from collections import Counter

from experiments.business import quote_batch
from scripts import quote_capture, quote_inquiry_trial, quote_report_trial
from triage import holmes_io, quote_statement


def _require(ok):
    if not ok:
        raise ValueError("unverified quote capture trial")


def _verdicts(session, rows, stats):
    refs = session.receipts
    _require(tuple(ref.call for ref in refs) == (1, 2))
    checks = []
    for claim in quote_statement.CLAIMS:
        block = quote_report_trial._report(len(rows), claim)
        check = session.inspect(block, refs)
        draft = session.preview(block, refs)
        bad = any(claim in quote_report_trial._FALSE[row["case"]] for row in rows)
        _require(check and check.state == ("counterexample" if bad else "confirmed"))
        _require((draft is not None) == bad)
        if bad:
            _require(draft["root_causes"][0]["evidence"][1] == check.replacement)
        checks.append((block, check))
        stats.update(corrected=int(bad), confirmed=int(not bad))
    return checks


def _trial(api, logs, groups, grouped):
    sessions = quote_capture._sessions(api, logs, groups, grouped=grouped)
    replies = [session.probe(session.requests) for session in sessions]
    stats = Counter()
    for i, own in enumerate(sessions):
        checks = _verdicts(own, groups[i]["observations"], stats)
        original = own.receipts
        for j, other in enumerate(sessions):
            if i == j or own.requests != other.requests:
                continue
            borrowed = (original[0], other.receipts[1])
            stats.update(swaps=1, identical=int(holmes_io._same_json(replies[i], replies[j])))
            for block, _ in checks:
                _require(own.inspect(block, borrowed) is None and own.preview(block, borrowed) is None)
                stats.update(rejected=1)
        # Foreign submissions must not poison the intact owner.
        _require(all(own.inspect(block, original) == check for block, check in checks))
    return dict(stats)


def measure(api, logs, groups):
    formats = {mode: _trial(api, logs, groups, mode == "grouped") for mode in ("plain", "grouped")}
    _require(formats["plain"] == formats["grouped"])
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {"dispatches": {"frontend": len(groups) * 2, "probes": len(groups) * 2}, "formats": formats}


def run(source, logs_source, frontend, repeats=1):
    return quote_inquiry_trial._repeat(source, logs_source, frontend, repeats, quote_batch.capture, measure)


def main(argv=None):
    quote_inquiry_trial._main(argv, __doc__, run)


if __name__ == "__main__":
    main()
