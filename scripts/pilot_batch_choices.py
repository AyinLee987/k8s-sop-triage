"""R304. Keep first-interruption and per-request decisions on identical original prefixes."""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from scripts import harness_session as h
from scripts import pilot_notice_freeze as seal
from scripts import pilot_notice_score as ref
from scripts import pilot_tool_receipts as obs
from triage import decision_drift, holmes_io
from triage.redecision import require

DOC = seal.pilots.ROOT / "docs" / "PILOT_BATCH_CHOICES.json"
DIGEST = "47e3c6a72dd8e5496c568d6e287b4cb781869b90e5310b7cdc64374ce1d944b5"
STRATEGIES = ("original", "log_once", "log_all", "local_all")


def local(call):
    """A cheap baseline. Do not interpret duplicate keys or resource limits as JSON syntax errors."""
    fn = call["function"]
    if fn["name"] != obs.LOG:
        return False
    try:
        data = holmes_io.parse_object(fn["arguments"])
    except json.JSONDecodeError:
        return True
    except (ValueError, RecursionError):
        return False
    return any(data.get(k) == "null" for k in ("start_time", "end_time"))


def candidates(prefix):
    step = decision_drift.pending(prefix, compacted=False)
    require(step is not None)
    return {
        action["issued"]
        for action in decision_drift.actions(step)
        if action["turn"] == step["turn"]
        and action["kind"] in ("literal_log_time", "invalid_arguments")
    }


def choices(history, notice):
    marked = {strategy: [] for strategy in STRATEGIES}
    if notice["state"] == "first" and notice["phase"] == "draft":
        marked["original"] = ref.position(notice)["ids"]
    offset = 0
    for i, msg in enumerate(history):
        if msg["role"] != "assistant" or not (calls := msg.get("tool_calls")):
            continue
        logs = {
            j: c
            for j, c in enumerate(calls, offset + 1)
            if c["function"]["name"] == obs.LOG
        }
        offset += len(calls)
        if logs:
            found = sorted(logs.keys() & candidates(history[: i + 1]))
            if found and not marked["log_once"]:
                marked["log_once"] = found
            marked["log_all"].extend(found)
            marked["local_all"].extend(j for j, c in logs.items() if local(c))
    return marked


def assess(rows, ids):
    picked = set(ids)
    require(len(picked) == len(ids) and picked <= {row["issued"] for row in rows})
    reference = ref.first(rows, lambda r: r["outcome"] in obs.REJECT)
    earliest = ref.first(rows, lambda r: r["issued"] in picked)
    first_batch = set(reference["ids"] if reference else ())
    common = picked & first_batch
    groups = defaultdict(list)
    for r in rows:
        groups[r["turn"]].append(r)
    tally = Counter()
    whole = []
    affected = []
    for turn, batch in groups.items():
        marked = {r["issued"] for r in batch if r["issued"] in picked}
        errors = {r["issued"] for r in batch if r["outcome"] in obs.REJECT}
        if not marked:
            continue
        tally["batches"] += 1
        tally["caught"] += len(errors & marked)
        tally["not_rejected"] += len(marked - errors)
        if len(errors) == len(batch) and errors == marked:
            whole.append(turn)
        if len(marked) < len(batch):
            affected.append(turn)
        for r in batch:
            if r["issued"] in marked:
                continue
            reason = r["outcome"]
            if reason == "returned":
                tally["ordinary"] += 1
            elif reason in ("empty", "no_data"):
                tally["empty"] += 1
            elif reason in obs.REJECT:
                tally["other_rejection"] += 1
            else:
                tally["other_failure"] += 1
    return {
        "ids": ids,
        "first": ref.compare(earliest, reference),
        "first_calls": len(common),
        "fully_covered": whole,
        "other_calls_in_batch": affected,
        "tally": dict(sorted(tally.items())),
    }


def summarize(samples, key):
    rows = [m[key] for m in samples.values()]
    totals = Counter()
    for r in rows:
        totals.update(r["tally"])
    matched = [case for case, m in samples.items() if m[key]["fully_covered"]]
    return {
        "first": dict(sorted(Counter(r["first"] for r in rows).items())),
        "first_calls": sum(r["first_calls"] for r in rows),
        "whole": sum(len(r["fully_covered"]) for r in rows),
        "whole_cases": sorted({case.split("-")[0] for case in matched}),
        "with_peers": sum(len(r["other_calls_in_batch"]) for r in rows),
        "tally": dict(sorted(totals.items())),
    }


def recover():
    frozen = seal.verified()
    reference = ref.verified()
    samples = {}
    receipts = {}
    batches = Counter()
    for case, raw in seal.pilots.verified():
        history = seal.messages(raw)
        marks = choices(history, frozen[case])
        rows = obs.audit(history, raw["tool_calls"])
        receipts[case] = rows
        require(ref.score(rows, frozen[case]) == reference["reports"][case])
        for turn in sorted({r["turn"] for r in rows}):
            group = [r for r in rows if r["turn"] == turn]
            n = sum(r["outcome"] in obs.REJECT for r in group)
            batches["all" if n == len(group) else "mixed" if n else "none"] += 1
        samples[case] = {k: assess(rows, v) for k, v in marks.items()}
    require(h.digest(receipts) == reference["receipt_digest"])
    return {
        "reference": ref.DIGEST,
        "batches": dict(sorted(batches.items())),
        "equal_on": sum(
            x["log_all"]["ids"] == x["local_all"]["ids"] for x in samples.values()
        ),
        "totals": {k: summarize(samples, k) for k in STRATEGIES},
        "cases": samples,
    }


def verified():
    result = h.get(DOC)
    require(h.digest(result) == DIGEST and result["reference"] == ref.DIGEST)
    return result


if __name__ == "__main__":
    result = verified()
    require(h.digest(recover()) == DIGEST)
    print(h.encode({k: v for k, v in result.items() if k != "cases"}))
