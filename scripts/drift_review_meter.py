"""Local reference token counts for first self-review inputs. No provider calls, price or text export."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    drift_first_budget,
    drift_first_log_budget,
    log_table_eval,
    redecision,
)
from triage import drift_prompt, drift_review_logs, drift_self_review
from triage.redecision import require

_CAP = 65536
_RATES = (0, 10, 50, 100)


def _wire(message):
    return json.dumps(
        {k: v for k, v in message.items() if k != "token_count"},
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _prices(full, small, common, lost):
    """Per-record inputs only. One cold case and a hypothetical stable prior request.

    Under the second assumption, the full arm hits common+lost, the other
    hits common. Prices are percentages of an arbitrary uncached input unit.
    """
    require(0 <= common <= small and 0 <= lost and common + lost <= full)
    out = Counter(saved_cold=full - small, common=common, lost=lost)
    for rate in _RATES:
        diff = 100 * (full - small) - (100 - rate) * lost
        out[f"cheaper_{rate}"] = int(diff > 0)
        out[f"dearer_{rate}"] = int(diff < 0)
        out[f"same_{rate}"] = int(diff == 0)
        out[f"saved_hundredths_{rate}"] = diff
    return out


def _category(index, m, latest):
    if m["role"] not in ("tool", "assistant"):
        return "initial"
    when = "latest" if index >= latest else "prior"
    if m["role"] == "assistant":
        return when + "_requests"
    return when + ("_logs" if m["name"] == "fetch_pod_logs" else "_other")


def _sizes(rows, count):
    _, issued = drift_prompt._checked_history(rows)
    slots = drift_review_logs.candidates(rows, issued)
    costs = drift_first_log_budget.split(rows)
    full = [*rows, drift_self_review.first_question()]
    compact = drift_review_logs._view(rows, slots) if slots else full
    require(costs["retained"] and costs["pages"] == len(slots))
    latest = max(i for i, m in enumerate(rows) if m["role"] == "assistant")
    cut = min(slots.values(), default=latest)
    result = Counter(cases=1, recorded=costs["tokens"], projected=costs["tokens_256"], pages=len(slots))
    # Count each normalized message separately; never pretend this is a model's chat template.
    original = changed = 0
    previous = shared = 0
    for i, m in enumerate(rows):
        before = count(_wire(m))
        require(type(before) is int and before > 0)
        if i in slots.values():
            require(i < latest)
            after = count(_wire(compact[i]))
            require(type(after) is int and after > 0)
            result["replacement"] += after
        else:
            require(m == compact[i])
            after = before
        result[_category(i, m, latest)] += after
        original += before
        changed += after
        if i < latest:
            previous += before
        if i < cut:
            shared += before
    a, b = count(_wire(full[-1])), count(_wire(compact[-1]))
    require(all(type(n) is int and n > 0 for n in (a, b)))
    result.update(
        full=original,
        short=changed,
        full_question=a,
        short_question=b,
        full_fits=int(original <= _CAP),
        short_fits=int(changed <= _CAP),
        newly_fits=int(changed <= _CAP < original),
        no_longer_fits=int(original <= _CAP < changed),
        projected_fits=int(costs["tokens_256"] <= _CAP),
        projection_flip=int((changed <= _CAP) != (costs["tokens_256"] <= _CAP)),
        over_without_old_tools=int(changed - result["prior_other"] - result["prior_logs"] > _CAP),
    )
    result.update(_prices(original + a, changed + b, shared, previous - shared))
    return result


def audit(history, count):
    case = drift_first_budget.measure(history)
    require(case is not None)
    if case.first is None:
        return None
    starts = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    result = _sizes(history[: starts[case.first]], count)
    require(result["recorded"] == case.start + sum(case.batches[: case.first]))
    return result


def aggregate(groups):
    by = {name: Counter() for name in ("within", "large", "previously_over_after_edit")}
    no_first = 0
    for row in groups:
        if row is None:
            no_first += 1
            continue
        group = "large" if row["recorded"] > _CAP else "within"
        by[group].update(row)
        if group == "large" and row["projected"] > _CAP:
            # Subset only. No event names, per-run sizes, tool text or IDs.
            by["previously_over_after_edit"].update(row)
    return {"no_first": no_first, **by}


def run(path):
    count = log_table_eval.local_tokenizer(path)
    report = aggregate(audit(h, count) for _, h, _ in redecision.histories())
    require(report["no_first"] == 6 and report["within"]["cases"] == 11)
    require(report["large"]["cases"] == 7 and report["previously_over_after_edit"]["cases"] == 2)
    require(report["large"]["pages"] == 80 and report["large"]["projected"] == 429086)
    return {"reference_sha256": log_table_eval.TOKENIZER_SHA, **report}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tokenizer", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.tokenizer), sort_keys=True))
    except Exception:  # noqa: BLE001 - never print private text or tokenizer diagnostics
        raise SystemExit("Could not verify self-review metering.") from None
