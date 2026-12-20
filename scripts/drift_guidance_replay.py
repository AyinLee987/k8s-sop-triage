"""Compare three fixed Holmes input paths without invoking any recorded operation."""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import time
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_prompt_replay as location
from scripts import drift_stream_replay as replay
from scripts import incident_stream_replay as stream
from triage import (
    decision_drift,
    drift_guidance,
    drift_prompt,
    drift_repair,
    endpoint_query,
    holmes_io,
    log_precision,
    query_review,
)
from triage.redecision import require


def _expected(history, report):
    """Construct the offline oracle independently of prompt generation; never pass it into choose."""
    originals = {
        v["issued"]: v
        for v in decision_drift.verified_actions(report)
        if v["issued"] is not None and v["verified_by"] == "draft"
    }
    turns = {v["turn"] for v in originals.values()}
    calls = [c for m in history if m["role"] == "assistant" for c in m.get("tool_calls") or ()]
    plan = {}
    seen = set()
    turn = 0
    for i, message in enumerate(history):
        if message["role"] != "assistant":
            continue
        turn += 1
        if turn not in turns:
            continue
        result = drift_repair.inspect(history[: i + 1], compacted=False)
        require(result["state"] == "ready" and result["turn"] == turn)
        for row in result["actions"]:
            n, rule = row["issued"], row["check"]
            require(n not in seen and originals[n]["turn"] == turn and originals[n]["kind"] == row["kind"])
            seen.add(n)
            if rule in drift_guidance._NOTES:
                plan.setdefault(turn + 1, {})[n] = (rule, drift_guidance._NOTES[rule])
            elif rule == "review" and originals[n]["kind"] == "invalid_field_selector":
                if originals[n]["selector"] == "literal_null":
                    params = query_review._object(calls[n - 1]["function"]["arguments"])
                    require(params["field_selector"] == "null")
                    parts = [
                        text
                        for key, text in (
                            ("label_selector", drift_guidance._LABEL),
                            ("filter_pattern", drift_guidance._FILTER),
                        )
                        if params.get(key) == "null"
                    ]
                    if parts:
                        plan.setdefault(turn + 1, {})[n] = (
                            "review_selector",
                            drift_guidance._FIELD + "".join(parts),
                        )
            elif rule == "shared_revision_query":
                source = row["same_as_issued"]
                require(source in plan[turn + 1] and source < n)
                plan[turn + 1][n] = (rule, f"可与 #{source} 核对同一份拟议查询，勿重复发出。")
    require(seen == set(originals))
    # Cross-check the incremental path with the original draft and full offline report.
    nested = {
        (d["turn"], d["issued"])
        for d in report.get("address_checks", ())
        if d["stage"] == "draft" and d["nested_ports"]
    }
    # A repeated access already visible in the draft wins action deduplication.
    # Only the independent receipt can show whether this query reached that error.
    for item in report.get("address_checks", ()):
        n, t = item["issued"], item["turn"]
        if item["stage"] != "reply" or item["state"] != "exact" or (t, n) not in nested:
            continue
        require(item["visible_from"] == t + 1)
        request = query_review._object(calls[n - 1]["function"]["arguments"])
        shape = endpoint_query._projection(request["jq_expr"], include_lengths=True)
        require(shape.port_key)
        if shape.slice_key is None:
            require(n not in plan.setdefault(t + 1, {}))
            plan[t + 1][n] = ("nested_ports", drift_guidance._NESTED_PORTS)
    return plan


def _strip(original, actual, numbers, additions):
    """Require every expected caution on the already verified reply, then check the original suffix too."""
    require(len(original) == len(actual))
    found = {}
    restored = list(actual)
    size = 0
    for i, (old, new) in enumerate(zip(original, actual, strict=True)):
        if old["role"] != "tool" or holmes_io._same_json(old, new):
            continue
        n = numbers[old["tool_call_id"]]
        require(new["tool_call_id"] == old["tool_call_id"])
        prefix = old["content"]
        require(new["content"].startswith(prefix))
        tail = new["content"][len(prefix) :]
        size += len(tail.encode("utf8"))
        if n in additions:
            rule, note = additions[n]
            expected = "\n\n" + drift_guidance._MARK + note
            require(tail.startswith("\n\n" + drift_prompt._VERIFIED))
            require(n not in found and tail.endswith(expected) and tail.count(drift_guidance._MARK) == 1)
            found[n] = (rule, len(expected.encode("utf8")))
            restored[i] = {**new, "content": new["content"][: -len(expected)]}
        else:
            require(drift_guidance._MARK not in tail)
    require(found.keys() == additions.keys() and size <= 1024)
    return restored, found, size


class _Clocked(replay._Probe):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.times = []

    def next_verified_input(self, *args, **kwargs):
        start = time.perf_counter_ns()
        out = super().next_verified_input(*args, **kwargs)
        self.times.append(time.perf_counter_ns() - start)
        return out


class _Arm(location._Replay):
    def __init__(self, history, archive, expected, guided):
        super().__init__(history, archive, expected, verified=True)
        self.additions = _expected(history, expected) if guided else {}
        self.stats = Counter()
        self.max_bytes = 0

    def _capture(self, *args, **kwargs):
        require(self.observer is None)
        self.observer = _Clocked(*args, **kwargs)
        return self.observer

    def _complete(self, *, messages, stream, **kwargs):
        original = self.history[: len(messages)]
        checks = self.additions.get(self.calls + 1, {})
        restored, found, size = _strip(original, messages, self.numbers, checks)
        self.max_bytes = max(self.max_bytes, size)
        if found:
            self.stats["inputs"] += 1
        for rule, length in found.values():
            self.stats["notes"] += 1
            self.stats["bytes"] += length
            self.stats[rule] += 1
        return super()._complete(messages=restored, stream=stream, **kwargs)


def _timing(items):
    if not items:
        return {"calls": 0}
    samples = sorted(items)
    return {
        "calls": len(samples),
        "median_ms": round(statistics.median(samples) / 1e6, 2),
        "p95_ms": round(samples[math.ceil(len(samples) * 0.95) - 1] / 1e6, 2),
    }


def _first_stats(report, edits, additions):
    """Only for lab scoring after the calls. Count first-batch ties once by their original ID."""
    first = {v["issued"] for v in decision_drift.first_verified(report) if v["issued"] is not None}
    if not first:
        return Counter()
    origins = {v["issued"] for group in edits for v in group["changes"]}
    require(first <= origins)
    extra = {n for group in additions.values() for n in group}
    require(extra <= origins)
    return Counter(
        runs=1,
        actions=len(first),
        with_guidance=len(first & extra),
        any_guidance=int(bool(first & extra)),
        all_guided=int(first <= extra),
    )


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    arms = [
        stream.loop._compile(source, True, shadow=True, verified_prompt=True, repair_guidance=flag)
        for flag in (False, True)
    ]
    totals, adds, first, located = Counter(), Counter(), Counter(), Counter()
    timings = {"location": [], "guidance": [], "location_when_added": [], "guidance_when_added": []}
    max_bytes = [0, 0]
    for index, (_, h, archive) in enumerate(stream.trial.histories()):
        full = decision_drift.locate(h, compacted=False)
        require(full and full["last"] == "answer")
        original = stream._Replay(h, archive)
        counts = original.drive(plain)
        require(original.observer is None)
        trials = [_Arm(h, archive, full, flag) for flag in (False, True)]
        for i in (0, 1) if index % 2 == 0 else (1, 0):
            arm = trials[i]
            require(arm.drive(arms[i]) == counts)
            require(arm.issued == original.issued and arm.receipts == original.receipts)
            require(arm.observer.observed == arm.calls == len(arm.observer.times))
            require([r["turn"] for r in arm.edits] == sorted(arm.plan))
            replay.check(arm.observer.steps, full)
            name = ("location", "guidance")[i]
            timings[name].extend(arm.observer.times)
            timings[name + "_when_added"].extend(arm.observer.times[t - 1] for t in trials[1].additions)
            max_bytes[i] = max(max_bytes[i], arm.max_bytes)
        old, new = trials
        require(old.edits == new.edits and not old.stats)
        require(new.stats["inputs"] == len(new.additions))
        require(new.stats["notes"] == sum(len(v) for v in new.additions.values()))
        totals.update(counts)
        located["inputs"] += len(old.edits)
        located["locations"] += sum(len(r["changes"]) for r in old.edits)
        first.update(_first_stats(full, old.edits, new.additions))
        adds.update(new.stats)
        adds["runs"] += bool(new.stats)
    require(totals["runs"] == 24 and totals["batches"] == 451 and totals["tool_replies"] == 898)
    return {
        "holmes_ref": log_precision.SHA,
        "per_arm": totals,
        "locations_in_both_prompt_arms": located,
        "first_tool_batch": first,
        "guidance": adds,
        "max_total_bytes": max_bytes,
        "timing": {k: _timing(v) for k, v in timings.items()},
        "live_model_calls": 0,
        "live_tool_calls": 0,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args()
    try:
        print(json.dumps(run(args.source), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - no raw archived request or response in output
        cli.exit(2, "Unable to verify the three model input paths.\n")
