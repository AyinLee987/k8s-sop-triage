"""Read the same evidence before and after cache insertion and at the next completion.

Use only the approved learning set. Replay the archived model decisions in
both delivery orders. Neither branch executes tools or requests new answers.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from itertools import groupby
from pathlib import Path

from scripts import drift_stream_replay as replay
from scripts import incident_stream_replay as stream
from triage import decision_drift, holmes_io
from triage.redecision import require


def _reverse_batches(history):
    rows = []
    for tool, group in groupby(history, key=lambda m: m["role"] == "tool"):
        batch = list(group)
        rows.extend(reversed(batch) if tool else batch)
    return rows


class _Reader(replay._Replay):
    def __init__(self, history, archive):
        super().__init__(history, archive)
        self.batches = []
        self.cache_additions = 0
        self.reordered_rejected = 0
        self.multiple = 0

    def _read(self, messages):
        return self.observer.first_verified_after_replies(messages, compacted=False)

    def _count(self, messages, *args):
        if not messages or messages[-1]["role"] != "tool":
            return super()._count(messages, *args)
        before = self._read(messages)
        require(before and before["through_turn"] == len(self.batches) + 1)
        tail = messages[-before["replies"] :]
        require(tail and all(m["role"] == "tool" and "token_count" not in m for m in tail))
        result = super()._count(messages, *args)
        require(all(holmes_io.valid_counter(m["token_count"]) for m in tail))
        self.cache_additions += len(tail)
        after = self._read(messages)
        require(holmes_io._same_json(before, after))
        self.batches.append(after)
        if len(tail) >= 2:
            self.multiple += 1
            # Local negative control only. Do not pass the altered view to
            # the completion or to the delivery loop.
            altered = [*messages[: -len(tail)], *reversed(tail)]
            require(self._read(altered) is None)
            self.reordered_rejected += 1
        return result

    def _complete(self, *, messages, stream, **kwargs):
        if self.calls:
            require(len(self.batches) == self.calls)
            require(holmes_io._same_json(self.batches[-1], self._read(messages)))
        return super()._complete(messages=messages, stream=stream, **kwargs)


def _run(history, archive, plain, observed):
    reference = stream._Replay(history, archive)
    reader = _Reader(history, archive)
    counts = reference.drive(plain)
    require(reader.drive(observed) == counts)
    require(reader.issued == reference.issued and reader.receipts == reference.receipts)
    require(reader.observer.observed == reader.calls)
    expected = decision_drift.locate(history, compacted=False)
    replay.check(reader.observer.steps, expected)
    matched = replay.check_batches(reader.batches, expected, history)
    require(matched["complete_batches"] == counts["batches"])
    require(reader.cache_additions == counts["tool_replies"])
    require(reader.reordered_rejected == reader.multiple)
    counts.update(
        checked_three_times=matched["complete_batches"],
        multi_reply_batches=reader.multiple,
        later_reorders_rejected=reader.reordered_rejected,
        caches_added=reader.cache_additions,
        first_batches=matched["first_batches"],
    )
    first = reader.observer.first_verified
    require(holmes_io._same_json(first, decision_drift.first_verified(expected)))
    return counts, first


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    observed = stream.loop._compile(source, True, shadow=True)
    recorded, reversed_order = Counter(), Counter()
    differences = 0
    for _, history, archive in stream.trial.histories():
        original, first = _run(history, archive, plain, observed)
        other, second = _run(_reverse_batches(history), archive, plain, observed)
        recorded.update(original)
        reversed_order.update(other)
        differences += not holmes_io._same_json(first, second)
    for counts in (recorded, reversed_order):
        require(counts["runs"] == 24 and counts["batches"] == 451 and counts["tool_replies"] == 898)
        require(counts["multi_reply_batches"] > 0)
    # A regression check for the frozen decisions, not an assumption for new histories.
    require(not differences)
    return {"recorded": recorded, "reversed": reversed_order, "different_first": differences}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - never display archived content
        parser.exit(2, "Could not verify the completed batches.\n")
