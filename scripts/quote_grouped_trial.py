"""Compare repeated and grouped observations over identical dispatches and reports."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import replace

from experiments.business import quote_batch
from scripts import (
    quote_batch_trial,
    quote_inquiry_trial,
    quote_probe_dispatch,
    quote_report_trial,
)
from triage import (
    holmes_io,
    quote_batch_review,
    quote_grouped,
    quote_statement,
    quote_targets,
)


def _require(ok):
    if not ok:
        raise ValueError("unverified grouped observation")


def _dispatch(session, read, grouped):
    session.frontend()
    first = deepcopy(session.messages)
    (group,) = quote_targets.fresh(first)
    ids = [t.request for t in group.targets]

    def backend(requests):
        rows = read(requests)
        return quote_grouped.pack(requests, rows) if grouped else rows

    payload = session.batch(ids, backend)
    size = quote_inquiry_trial._bytes(session)
    _require(holmes_io._same_json(first, session.messages[:2]))
    if grouped:
        plain, ref = quote_grouped.unpack(ids, payload)
    else:
        plain = payload
        ref = {row["request"]: (i,) for i, row in enumerate(payload["rows"], 1)}
    checked = quote_batch_review.review(group.targets, plain)
    _require(checked is not None)
    observations = {r["request"]: r for r in plain["rows"]}
    _require(len(observations) == len(ids))
    if grouped:
        for identifier, (a, b) in ref.items():
            _require(payload["rows"][a - 1]["requests"][b - 1] == identifier)
    _require(session.reads == 2 and len(session.history) == 2)
    edits = []
    batches = ((tuple(ids), payload),)
    for claim in quote_statement.CLAIMS:
        block = quote_report_trial._report(len(ids), claim)
        decision = quote_statement.inspect(block, first, batches, grouped=grouped)
        draft = quote_statement.preview(block, first, batches, grouped=grouped)
        _require(decision is not None and decision.claim == claim)
        _require((draft is not None) == (decision.state == "counterexample"))
        if draft:
            _require(draft["root_causes"][0]["evidence"][1] == decision.replacement)
        edits.append(decision)
    return first, session.messages[2], observations, checked, ref, edits, size, len(payload["rows"])


def _compare(api, logs, group):
    old, new = (
        _dispatch(
            quote_probe_dispatch.BatchSession(api, logs, group["lines"]), quote_batch_trial._reader(group), flag
        )
        for flag in (False, True)
    )
    _require(holmes_io._same_json(list(old[:3]), list(new[:3])) and old[3] == new[3])
    n = len(old[3])
    # Check the old results against the independent trial labels. Check
    # the actual group and within-group ordinal against the first witness.
    score = quote_report_trial._score(group["observations"], tuple(range(n)), old[5])
    _require(not score["false_edits"] and not score["wrong_confirmations"])
    (targets,) = quote_targets.fresh(old[0])
    for plain, compact in zip(old[5], new[5], strict=True):
        _require(replace(compact, replacement=plain.replacement) == plain)
        if not plain.replacement:
            _require(not compact.replacement)
            continue
        culprit = next(
            i
            for i, obs in enumerate(group["observations"])
            if plain.claim in quote_report_trial._FALSE[obs["case"]]
        )
        key = targets.targets[culprit].request
        (ordinal,) = old[4][key]
        cluster, member = new[4][key]
        before = f"补查 #2 第 {ordinal} 条。"
        after = f"补查 #2 第 {cluster} 组第 {member} 笔。"
        _require(
            before in plain.replacement and compact.replacement == plain.replacement.replace(before, after)
        )
    return {
        "requests": n,
        "reports": score["reports"],
        "corrected": score["corrected"],
        "confirmed": score["confirmed"],
        "unique_records": new[7],
        "plain_bytes": old[6],
        "grouped_bytes": new[6],
    }


def measure(api, logs, groups):
    _require(len(groups) == 9)
    rows = [_compare(api, logs, g) for g in groups]
    totals = Counter()
    for row in rows:
        totals.update(row)
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {
        "dispatches": {"frontend": 2 * len(groups), "probes": 2 * len(groups)},
        "totals": dict(totals),
        "peak_bytes": {k: max(r[k] for r in rows) for k in ("plain_bytes", "grouped_bytes")},
        "pages": rows,
    }


def run(source, logs_source, frontend, repeats=1):
    return quote_inquiry_trial._repeat(source, logs_source, frontend, repeats, quote_batch.capture, measure)


def main(argv=None):
    quote_inquiry_trial._main(argv, __doc__, run)


if __name__ == "__main__":
    main()
