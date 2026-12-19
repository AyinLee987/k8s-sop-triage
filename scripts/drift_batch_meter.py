"""Offline sensitivity of a detached current-batch cross-check. No API or model calls."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_review_meter as meter
from scripts import log_table_eval, redecision
from triage import decision_drift, drift_batch_review, holmes_io
from triage.redecision import require


def _measure(rows, cut, count):
    # Compare the same local task for all three inputs. The earlier meter
    # supplies the historical costs only, excluding its different question.
    base = meter._sizes(rows, count)
    full, logs = base["full"], base["short"]
    first, last = cut
    compact = rows[:first] + rows[last:]
    current = sum(count(meter._wire(m)) for m in compact)
    q = count(meter._wire(drift_batch_review._question()))
    require(type(q) is int and q > 0)
    common = base["initial"]
    require(common + base["latest_requests"] + base["latest_logs"] + base["latest_other"] == current)
    require(current <= logs <= full)
    cost = Counter(
        reviews=1,
        full=full,
        logs=logs,
        current=current,
        question=q,
        full_fits=int(full <= meter._CAP),
        logs_fit=int(logs <= meter._CAP),
        current_fits=int(current <= meter._CAP),
        gained=int(current <= meter._CAP < logs),
        gained_with_question=int(current + q <= meter._CAP < logs + q),
        fits_with_question=int(current + q <= meter._CAP),
        over_after_logs=int(logs > meter._CAP),
    )
    for cap in (8192, 16384, 32768):
        cost[f"current_fits_{cap}"] = int(current <= cap)
    cost.update(meter._prices(full + q, current + q, common, full - current))
    if first < last:
        view = drift_batch_review._view(rows, cut)
        require(holmes_io._same_json(view[:first] + view[first + 1 : -1], compact))
        marked = sum(count(meter._wire(m)) for m in view)
        require(marked > current + q and view[-1] == drift_batch_review._question())
        cost.update(
            marked_views=1,
            marked=marked,
            boundary=marked - current - q,
            marked_fits=int(marked <= meter._CAP),
            marked_fits_32768=int(marked <= 32768),
            marked_fits_16384=int(marked <= 16384),
        )
        prices = meter._prices(full + q, marked, common, full - current)
        cost.update({"marked_" + k: v for k, v in prices.items()})
    return cost


def audit(history, count):
    require(history and history[-1]["role"] == "assistant" and not history[-1].get("tool_calls"))
    result = Counter(runs=1)
    found = []
    for i, m in enumerate(history):
        if m["role"] != "assistant" or not m.get("tool_calls"):
            continue
        end = i + 1 + len(m["tool_calls"])
        require(end < len(history) and history[end]["role"] == "assistant")
        rows = history[:end]
        actions, state, cut = drift_batch_review._check(rows)
        result.update(batches=1, calls=end - i - 1, actions=len(actions), affected_batches=int(bool(actions)))
        result["batch_" + state] += 1
        result["held_actions"] += len(actions) if cut is None else 0
        if actions and not found:
            result.update(first_runs=1, first_actions=len(actions))
            result["first_" + state] += 1
            if cut is None:
                result["first_held"] += 1
            else:
                result.update(_measure(rows, cut, count))
        found.extend(actions)
    # Only now compare the frozen local decisions to the terminal record.
    full = decision_drift.locate(history, compacted=False)
    require(full and full["last"] == "answer" and full["turns"] == result["batches"] + 1)
    expected = [v for v in decision_drift.verified_actions(full) if v["issued"] is not None]
    require(holmes_io._same_json(expected, found))
    return result


def run(path):
    count = log_table_eval.local_tokenizer(path)
    result = Counter()
    for _, history, _ in redecision.histories():
        result.update(audit(history, count))
    require((result["runs"], result["batches"], result["calls"]) == (24, 451, 898))
    require(
        (result["first_runs"], result["first_actions"], result["affected_batches"], result["actions"])
        == (18, 21, 37, 40)
    )
    require(result["reviews"] + result["first_held"] == result["first_runs"])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tokenizer", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.tokenizer), sort_keys=True))
    except Exception:  # noqa: BLE001 - never display private artifacts or tokenization errors
        raise SystemExit("Batch review comparison could not be verified.") from None
