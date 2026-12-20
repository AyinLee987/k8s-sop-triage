"""Changing reads of the same frontend Pod. Use the pinned dispatcher with synthetic readers."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from scripts import cart_write_repair_delivery as delivery
from scripts import log_delivery_repro as lab
from triage import cart_write_filter, log_preview
from triage.redecision import require

# Equal labels stand for equal content and container milliseconds. Labels
# themselves are not delivered. A time change need not change the message.
EVENTS = {
    "a": (610, "one", 500),
    "b": (752, "two", 302),
    "c": (910, "three", 302),
    "d": (1340, "four", 500),
    "n": (950, "other", 200),
    "e": (1740, "extra", 500),
    "s": (610, "one", 302),
    "t": (611, "one", 500),
    "x": (1620, "one", 500),
    "j": (410, "one", 500),
    "k": (1740, "two", 302),
    "m": (410, "two", 302),
    "i": (640, "six", 503),
    "r": (840, "five", 404),
}


def line(name):
    ms, key, status = EVENTS[name]
    row = {
        "message": "request complete",
        "http.req.id": key,
        "http.req.method": "GET" if name == "n" else "POST",
        "http.req.path": "/cart",
        "http.resp.status": status,
        "http.resp.took_ms": 341,
    }
    return ms, json.dumps(row, separators=(",", ":"))


@dataclass(frozen=True)
class Read:
    current: str
    displayed: str
    previous: str | None = ""
    literal: bool = False
    tail: bool = False
    include_get: bool = False

    def case(self):
        pattern = (
            "POST /cart" if self.literal else "/cart" if self.include_get else cart_write_filter.COMPLETIONS
        )
        return lab.stages.Case(tuple(map(line, self.current)), include=pattern, limit=1 if self.tail else 120)

    def prior(self, _):
        return delivery.wire(lab.stages.Case(tuple(map(line, self.previous or ""))))

    def inputs(self):
        return (self.previous or "") + self.current


def hidden(names):
    return Read(names, "", literal=True)


@dataclass(frozen=True)
class Pair:
    first: Read
    second: Read
    # Hand-labelled counts of newly shown, still available but unseen,
    # and no longer supported by the second input, relative to the deficit.
    gap: tuple[int, int, int]


CASES = {
    "stable": Pair(hidden("b"), Read("b", "b"), (1, 0, 0)),
    "replaced": Pair(hidden("a"), Read("b", "b"), (0, 0, 1)),
    "noise": Pair(hidden("a"), Read("an", "a"), (1, 0, 0)),
    "displaced": Pair(hidden("a"), Read("an", "n", tail=True, include_get=True), (0, 1, 0)),
    "changed_status": Pair(hidden("a"), Read("s", "s"), (0, 0, 1)),
    "moved_clock": Pair(hidden("a"), Read("t", "t"), (0, 0, 1)),
    "outside": Pair(hidden("a"), Read("x", "x"), (0, 0, 1)),
    "previous_now": Pair(hidden("a"), Read("c", "ac", previous="a"), (1, 0, 0)),
    "previous_failed": Pair(hidden("a"), Read("b", "b", previous=None), (0, 0, 1)),
    "partial": Pair(hidden("ab"), Read("a", "a"), (1, 0, 1)),
    "mixed": Pair(hidden("abc"), Read("ab", "b", tail=True), (1, 1, 1)),
    "same_twice": Pair(Read("aa", "a", tail=True), Read("aa", "a", tail=True), (0, 1, 0)),
    "split_duplicate": Pair(Read("a", "a", previous="a", tail=True), Read("a", "a"), (0, 0, 1)),
    "both_copies": Pair(Read("aa", "a", tail=True), Read("aa", "aa"), (1, 0, 0)),
    "complement": Pair(Read("ab", "b", tail=True), Read("a", "a"), (1, 0, 0)),
    "repeat_visible": Pair(Read("ab", "b", tail=True), Read("b", "b"), (0, 0, 1)),
    "expanded": Pair(Read("ad", "a"), Read("ade", "e", tail=True), (0, 1, 0)),
    "already": Pair(Read("a", "a"), Read("b", "b"), (0, 0, 0)),
    "no_original": Pair(hidden("n"), Read("a", "a"), (0, 0, 0)),
}


def harness(root, spec, enabled=True, **kwargs):
    return lab._harness(
        root,
        enabled,
        cart_completions=True,
        synthetic_input=delivery.wire,
        previous_input=spec.prior,
        previous_failure="unavailable" if spec.previous is None else None,
        **kwargs,
    )


def validate(spec, out):
    body, footer = log_preview.split_output(out.call.result.data)
    require(footer and body.splitlines() == [line(x)[1] for x in spec.displayed])
    require(
        out.reads == 2
        and out.note
        and out.note["previous"] == ("failed" if spec.previous is None else "read")
    )


def _keys(names):
    return Counter(line(k) for k in names if k != "n" and 500 <= EVENTS[k][0] <= 1500)


def compare(pair):
    a, b = pair.first, pair.second
    t, u = _keys(a.inputs()), _keys(b.inputs())
    v, w = _keys(a.displayed), _keys(b.displayed)
    require(v <= t and w <= u)
    kept = t & (v | w)
    left = t - kept
    gap = (kept.total() - v.total(), (left & (u - kept)).total(), (left - (u - kept)).total())
    require(gap == pair.gap)
    if not t or t == v:
        return None

    def ids(items):
        return Counter(EVENTS[k][1] for k in items if k != "n" and 500 <= EVENTS[k][0] <= 1500)

    return {
        "page_sum": v.total() + w.total() >= t.total(),
        "request_id": ids(a.inputs()) <= ids(a.displayed) | ids(b.displayed),
        "whole_input": a.inputs() == b.inputs() and kept == t,
        "row_content": kept == t,
    }


def run(root):
    table = {}
    seen = {}
    for name, p in CASES.items():
        out = []
        for spec, end in ((p.first, 1500), (p.second, 2000)):
            result = harness(root, spec)(spec.case(), start=500 if end == 1500 else 0, end=end)
            validate(spec, result)
            out.append(json.dumps([result.client, result.message, result.note], allow_nan=False))
        if name in ("stable", "replaced"):
            seen[name] = out
        results = compare(p)
        if results:
            expected = p.gap[1:] == (0, 0)
            for method, flag in results.items():
                counts = table.setdefault(method, Counter())
                counts["pairs"] += 1
                counts["right"] += int(expected == flag)
                counts["false_complete"] += int(flag and not expected)
                counts["missed"] += int(not flag and expected)
    require(seen["stable"] == seen["replaced"])
    return {"cases": len(CASES), "observations": 2 * len(CASES), "scores": table}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
