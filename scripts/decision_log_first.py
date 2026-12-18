"""Read only the just-repaired log request before the next scripted completion."""

from __future__ import annotations

import os
from collections import Counter
from copy import deepcopy
from importlib.metadata import version
from itertools import product

from scripts import decision_log_repeat as loop
from scripts import decision_log_report as report

_require = loop._require


class _Checkpoint:
    def __init__(self):
        self.notes = []

    def __call__(self, guard, messages):
        before = deepcopy((messages, guard.latest, guard.adopted, guard.evidence))
        note = guard.completed_log_evidence(messages, compacted=False)
        _require(note == guard.completed_log_evidence(messages, compacted=False))
        _require((messages, guard.latest, guard.adopted, guard.evidence) == before)
        _require(guard.observed == len(self.notes))
        if note is not None:
            _require(guard.adopted["receipt"] == "awaiting" and guard.evidence is None)
        self.notes.append(note)


def _expected(position, first):
    ref = {"turn": 1, "issued": position, "completion_line": 1}
    witnesses = {}
    if first in (500, 503):
        witnesses["http_5xx"] = ref
    if first == 500:
        witnesses["http_500"] = ref
    return {
        "version": 1,
        "through_turn": 1,
        "source": position,
        "receipt": {"state": "nonempty", "shown": 1, "multiple_containers": False},
        "witnesses": witnesses,
    }


def _context(source, logs_source, cache_source):
    _require(all(version(k) == v for k, v in loop.loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    return loop.Box(
        source=source,
        logs=loop.pages.pinned._load(logs_source),
        count=loop.case.cache.load(cache_source),
        program=loop.loop._compile(source, True, shadow=True),
    )


def reproduce(source, logs_source, cache_source):
    ctx = _context(source, logs_source, cache_source)
    totals = {key: Counter() for key in ("observe", "adopt")}
    for first, position, reverse in product((200, 500, 503), (1, 2), (False, True)):
        same = []
        for second, omit in product((200, 500), (False, True)):
            for key, adopt in (("observe", False), ("adopt", True)):
                sample = report.Sample(ctx.logs, first, second)
                checkpoint = _Checkpoint()
                _, blocked, reads = loop._arm(
                    ctx,
                    True,
                    True,
                    omit,
                    adopt,
                    position=position,
                    reverse=reverse,
                    before_completion=checkpoint,
                    sample=sample,
                )
                start, note, end = checkpoint.notes
                _require(start is None and end is None)
                _require(note == (_expected(position, first) if adopt else None))
                _require(blocked == (adopt and not omit))
                if adopt:
                    same.append(note)
                stats = totals[key]
                stats.update(
                    streams=1, requests=3, reads=reads, blocked=int(blocked), early_receipts=int(bool(note))
                )
                if note:
                    stats.update(note["witnesses"].keys())
                    stats["without_witness"] += int(not note["witnesses"])
        _require(len(same) == 4 and all(n == same[0] for n in same))
    return {
        "synthetic": True,
        "model_calls": 0,
        "holmes_ref": loop.log_precision.SHA,
        "counter_source": loop.case.cache.SHA,
        "groups": totals,
    }
