"""Check what arrives at the frozen model after cart counts are appended to existing input notes."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from copy import deepcopy
from importlib.metadata import version
from pathlib import Path

from scripts import drift_cart_counts as cart
from scripts import drift_prompt_replay as location
from scripts import drift_stream_replay as replay
from scripts import incident_stream_replay as stream
from triage import decision_cart_counts, decision_drift, drift_prompt, holmes_io
from triage.redecision import require


def _changes(history, records):
    ids = [r["id"] for m in history if m["role"] == "assistant" for r in m.get("tool_calls") or ()]
    plan = {}
    for r in records:
        anchor = max(r["path"]["issued"], r["post"]["issued"])
        call = ids[anchor - 1]
        current = plan.setdefault(r["through_turn"] + 1, {})
        require(call not in current)
        text = decision_cart_counts._describe(r["path"], r["post"], r["three_digits"])
        current[call] = "\n\n" + drift_prompt._CART + text
    return plan


def _verify(original, baseline, actual, additions):
    require(len(original) == len(baseline) == len(actual))
    found = set()
    total = delta = 0
    for row, old, new in zip(original, baseline, actual, strict=True):
        expected = old
        if row["role"] == "tool":
            key = row["tool_call_id"]
            if key in additions:
                require(key not in found)
                found.add(key)
                expected = {k: v for k, v in old.items() if k != "token_count"}
                expected["content"] += additions[key]
                delta += len(additions[key].encode())
            require(expected["content"].startswith(row["content"]))
            total += len(expected["content"][len(row["content"]) :].encode())
        require(holmes_io._same_json(expected, new))
    require(total <= 1024 and found == additions.keys())
    return delta


class _Control(location._Replay):
    def __init__(self, history, archive, report, plan):
        super().__init__(history, archive, report, verified=True)
        self.planned = plan
        self.copies = {}

    def _complete(self, *, messages, stream, **kwargs):
        if self.calls + 1 in self.planned:
            self.copies[self.calls + 1] = deepcopy(messages)
        return super()._complete(messages=messages, stream=stream, **kwargs)


class _Delivery(location._Replay):
    def __init__(self, history, archive, report, control):
        super().__init__(history, archive, report, verified=True)
        self.control = control
        self.received = {}

    def _complete(self, *, messages, stream, **kwargs):
        turn = self.calls + 1
        if turn in self.control.planned:
            baseline = self.control.copies[turn]
            self.received[turn] = _verify(
                self.history[: len(baseline)], baseline, messages, self.control.planned[turn]
            )
            messages = baseline
        # At every other turn the original strict location verifier rejects stray edits.
        return super()._complete(messages=messages, stream=stream, **kwargs)


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    read = stream.loop._compile(source, True, shadow=True)
    arms = [
        stream.loop._compile(source, True, shadow=True, verified_prompt=True, cart_counts=option)
        for option in (False, True)
    ]
    totals = Counter()
    deliveries = {}
    for key, h, a in stream.trial.histories():
        inspected = cart._Read(h, a)
        counts = inspected.drive(read)
        report = decision_drift.locate(h, compacted=False)
        records = cart._match(h, a, inspected.observations)
        plan = _changes(h, records)
        control = _Control(h, a, report, plan)
        delivery = _Delivery(h, a, report, control)
        for arm, run in zip(arms, (control, delivery), strict=True):
            require(run.drive(arm) == counts)
            require(run.issued == inspected.issued and run.receipts == inspected.receipts)
            replay.check(run.observer.steps, report)
        require(control.edits == delivery.edits)
        require(delivery.received.keys() == control.copies.keys() == plan.keys())
        if plan:
            deliveries[key] = delivery.received
        totals.update(counts)
        totals["inputs"] += delivery.calls
        totals["location_inputs"] += len(control.edits)
        totals["cart_notes"] += len(records)
    require(
        (totals["runs"], totals["inputs"], totals["tool_replies"], totals["cart_notes"]) == (24, 475, 898, 2)
    )
    return {
        "per_arm": {k: v for k, v in totals.items() if k not in ("cart_notes", "location_inputs")},
        "verified_inputs": totals["location_inputs"],
        "cart_notes": totals["cart_notes"],
        "added_bytes_by_turn": deliveries,
        "live_tool_calls": 0,
        "live_model_calls": 0,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    try:
        print(json.dumps(run(cli.parse_args().source), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - no original content on errors
        cli.exit(2, "Could not verify delivery of cart count cautions.\n")
