"""First batch or every verified batch? Local message metering, no cache or model requests."""

from __future__ import annotations

import argparse
import json
from array import array
from collections import Counter
from pathlib import Path

from scripts import (
    drift_prompt_replay,
    drift_recurrence,
    drift_review_meter,
    log_table_eval,
    redecision,
)
from triage import decision_drift, drift_prompt
from triage.redecision import digest, require

_MODES = ("none", "first", "all")


def _overlap(keys, previous):
    if not keys:
        return "unknown"
    if not keys & previous:
        return "new"
    return "mixed" if keys - previous else "repeated"


def _omitted(facts):
    """Compare against all previous batches, then just the batch actually retained."""
    first = min((x.turn for x in facts), default=None)
    others = [x for x in facts if x.turn != first]
    result = Counter(
        omitted=len(others),
        affected=int(bool(others)),
        omitted_batches=len({x.turn for x in others}),
        with_first=int(first is not None),
        omitted_draft=sum(x.draft for x in others),
        omitted_reply=sum(not x.draft for x in others),
    )
    for x in others:
        previous = [p for p in facts if p.turn < x.turn and p.visible <= x.turn]
        for name, items in (("earlier", previous), ("shown", [p for p in previous if p.turn == first])):
            fields = {k for p in items for k in p.fields}
            result[name + "_" + _overlap(x.fields, fields)] += 1
    for name in ("earlier", "shown"):
        result[name + "_new_runs"] = int(bool(result[name + "_new"] or result[name + "_mixed"]))
    return result


def _shared(old, new):
    """Count the exact common token prefix of two concatenated message sequences.

    Consecutive inputs grow. A temporary suffix changes an earlier receipt
    only in the older input. Require that the first differing message actually
    diverges inside its encoding before reporting the split.
    """
    require(len(new) > len(old))
    common = 0
    for i, left in enumerate(old):
        right = new[i]
        if left is right or left == right:
            common += len(left)
            continue
        for j, (a, b) in enumerate(zip(left, right, strict=False)):
            if a != b:
                return common + j, len(right) - j, sum(map(len, new[i + 1 : len(old)]))
        raise ValueError("unverified divergence")
    return common, 0, 0


def _record(out, previous, current, original, notes):
    size = sum(map(len, current))
    common, within, later = _shared(previous, current)
    require(common + within + later == sum(map(len, original[: len(previous)])))
    added = size - sum(map(len, original))
    out.update(
        calls=1,
        prompts=int(bool(notes)),
        actions=len(notes),
        added_bytes=sum(n["added_bytes"] for n in notes),
        added_tokens=added,
        tokens=size,
        shared=common,
        unshared=size - common,
        shorter_prefix=int(bool(within or later)),
        diverging_message=within,
        later_replies=later,
        with_later_replies=int(bool(later)),
    )


def audit(history, encode):
    """Keep only per-message token IDs for this one investigation. No historical commands executed."""
    before = digest(history)
    starts = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    require(starts and starts[0] > 0 and starts[-1] == len(history) - 1)
    report = decision_drift.locate(history, compacted=False)
    require(report and report["last"] == "answer")
    plan = drift_prompt_replay._plan(report, verified=True)
    _, numbers = drift_prompt._checked_history(history[:-1])

    def tokens(m):
        return array("I", encode(drift_review_meter._wire(m)))

    base = [tokens(m) for m in history[:-1]]
    require(all(base))
    previous = {mode: [] for mode in _MODES}
    counts = {mode: Counter() for mode in _MODES}
    issued = []
    used = False
    for t, end in enumerate(starts, 1):
        prefix = history[:end]
        # The builder receives only the current prefix and a fixed byte budget.
        ready = drift_prompt._prepare(prefix, 1024, verified=True) if t > 1 else None
        if ready:
            require(ready["through_turn"] == t - 1)
        actual = ready["messages"] if ready else prefix
        notes = drift_prompt_replay._verify_input(prefix, actual, numbers, plan.get(t, {}))
        require(bool(notes) == bool(ready))
        issued.extend(n["issued"] for n in notes)
        original = base[:end]
        edited = list(original)
        if notes:
            for i in range(starts[t - 2] + 1, end):
                require(prefix[i]["role"] == "tool")
                if prefix[i] != actual[i]:
                    edited[i] = tokens(actual[i])
            require(sum(x is not y for x, y in zip(original, edited, strict=True)) == len(notes))
        for mode in _MODES:
            show = mode == "all" or (mode == "first" and not used)
            current = edited if show else original
            _record(counts[mode], previous[mode], current, original, notes if show else [])
            previous[mode] = current
        used |= bool(notes)
    facts, _ = drift_recurrence._freeze(history)
    require(issued == [x.issued for x in facts] and digest(history) == before)
    omissions = _omitted(facts)
    require(omissions["omitted"] == counts["all"]["actions"] - counts["first"]["actions"])
    require(omissions["omitted_batches"] == counts["all"]["prompts"] - counts["first"]["prompts"])
    return counts, omissions


def run(path):
    encode = log_table_eval.local_ids(path)
    totals = {mode: Counter() for mode in _MODES}
    omitted = Counter()
    for _, history, _ in redecision.histories():
        counts, lost = audit(history, encode)
        for mode in _MODES:
            totals[mode].update(counts[mode])
        omitted.update(lost)
        omitted["runs"] += 1
    require(omitted["runs"] == 24)
    for mode in _MODES:
        row = totals[mode]
        require(row["calls"] == 475)
        require(row["tokens"] - row["added_tokens"] == totals["none"]["tokens"])
        require(row["shared"] + row["diverging_message"] + row["later_replies"] == totals["none"]["shared"])
    require(totals["all"]["actions"] == 40 and totals["first"]["actions"] == 21)
    return {"reference_sha256": log_table_eval.TOKENIZER_SHA, "arms": totals, "omitted": omitted}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tokenizer", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.tokenizer), sort_keys=True))
    except Exception:  # noqa: BLE001 - suppress any private input or tokenizer diagnostics
        raise SystemExit("Could not verify notification budget.") from None
