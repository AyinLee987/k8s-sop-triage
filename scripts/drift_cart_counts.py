"""Compare the live cart read pairs with the offline, independently bound route pages."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_stream_replay as replay
from scripts import incident_stream_replay as stream
from scripts import tool_coach_replay
from triage import (
    decision_cart_counts,
    decision_drift,
    drift_prompt,
    holmes_io,
    log_precision,
    route_counts,
    trajectory,
)
from triage.redecision import require


class _Read(replay._Replay):
    def __init__(self, history, archive):
        super().__init__(history, archive)
        self.observations = []

    def _complete(self, *, messages, stream, **kwargs):
        if self.calls:
            current = self.observer.cart_count_checks(messages, compacted=False)
            require(current and current["through_turn"] == self.calls)
            self.observations.append(current)
        return super()._complete(messages=messages, stream=stream, **kwargs)


class _AnswerRead(_Read):
    """Capture the result at choice time and verify it again at the first post-append count."""

    def _capture(self, *args, **kwargs):
        require(self.observer is None)
        self.observer = replay._Probe(*args, **kwargs, check_answer=True)
        self.at_append = []
        return self.observer

    def _count(self, messages, *args):
        if messages and messages[-1]["role"] == "assistant":
            check = self.observer.answer_checks
            if messages[-1].get("tool_calls"):
                require(check is None)
            else:
                require(not self.observer.active and check is not None)
                self.at_append.append(check)
        return super()._count(messages, *args)


def _match(history, archive, batches):
    """Offline only. Use the archived call identity and route-specific page validation."""
    raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
    sent = tool_coach_replay._requests(history, archive)
    pages = {}
    for entry in route_counts.pairs(raw, trajectory.review(raw)):
        if entry["route"] not in ("GET /cart", "POST /cart"):
            continue
        side = "path" if entry["route"] == "GET /cart" else "post"
        for key in ("base", "three"):
            page = entry[key]
            slot = page["call"]
            require(slot not in pages)
            pages[slot] = (side, key == "three", page)
    records = []
    used = set()
    for turn, batch in enumerate(batches, 1):
        require(batch.keys() == {"through_turn", "pairs"})
        require(type(batch["through_turn"]) is int and batch["through_turn"] == turn)
        require(type(batch["pairs"]) is list)
        for item in batch["pairs"]:
            require(item.keys() == {"path", "post", "three_digits", "note"})
            slots = {}
            scopes = []
            for side in ("path", "post"):
                actual = item[side]
                n = actual["issued"]
                require(type(n) is int and 1 <= n <= len(sent))
                slot, origin, tool, params = sent[n - 1]
                require(tool == "fetch_pod_logs" and slot in pages and slot not in used)
                label, three, page = pages[slot]
                require(label == side and item["three_digits"] is three)
                expected = {
                    "issued": n,
                    "turn": origin,
                    **{k: page[k] for k in ("visible_from", "total", "matched", "available", "shown")},
                }
                require(holmes_io._same_json(expected, actual))
                scopes.append(route_counts._key(params))
                slots[side] = {**actual, "archive": slot}
                used.add(slot)
            require(scopes[0] and scopes[0] == scopes[1])
            require(
                item["note"]
                == decision_cart_counts._describe(slots["path"], slots["post"], item["three_digits"])
            )
            require(max(v["visible_from"] for v in slots.values()) == turn + 1)
            records.append({"through_turn": turn, "three_digits": item["three_digits"], **slots})
    # In the fixed cohort the offline pages form exactly two comparable pairs.
    require(used == pages.keys())
    return records


def run(source, *, check_answer=False):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    observed = stream.loop._compile(source, True, shadow=True)
    totals = Counter()
    located = {}
    answers = Counter()
    for name, h, archive in stream.trial.histories():
        original = stream._Replay(h, archive)
        read = (_AnswerRead if check_answer else _Read)(h, archive)
        counts = original.drive(plain)
        require(read.drive(observed) == counts and len(read.observations) == counts["batches"])
        require(read.issued == original.issued and read.receipts == original.receipts)
        replay.check(read.observer.steps, decision_drift.locate(h, compacted=False))
        if check_answer:
            expected = drift_prompt.verified_step(h, phase="answer", compacted=False, with_checks=True)
            require(holmes_io._same_json(read.at_append, [expected["answer_checks"]]))
            result = read.at_append[0]
            answers["at_append"] += 1
            answers["readable"] += result["format"]["readable"]
            answers["compared"] += result["routes"].get("compared", 0)
            for field in result["routes"].get("fields", []):
                answers["fields"] += 1
                answers["rows"] += len(field["rows"])
        records = _match(h, archive, read.observations)
        if records:
            located[name] = records
        totals.update(counts)
    require((totals["runs"], totals["batches"], totals["tool_replies"]) == (24, 451, 898))
    require(sum(map(len, located.values())) == 2)
    if check_answer:
        require(answers == Counter(at_append=24, readable=20, compared=6, fields=1, rows=5))
    return {
        **({"answers": answers} if check_answer else {}),
        "ref": log_precision.SHA,
        "per_arm": totals,
        "records": located,
        "live_model_calls": 0,
        "live_tool_calls": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--check-answer", action="store_true")
    try:
        options = parser.parse_args()
        print(
            json.dumps(
                run(options.source, check_answer=options.check_answer), allow_nan=False, sort_keys=True
            )
        )
    except Exception:  # noqa: BLE001 - fail closed without printing any transcript
        parser.exit(2, "Failed to validate the cart log checks.\n")
