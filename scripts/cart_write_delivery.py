"""Check one synthetic, explicitly reviewed text copy in a local Holmes loop.

This experiment has no live entry point. Only the built-in fixtures can exercise
the review choices below. No real person, model, tool approval or cluster is used.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from functools import partial
from itertools import product
from pathlib import Path

from scripts import cart_write_stream as trial
from triage import (
    cart_stream,
    cart_write_qualification,
    decision_preview_observer,
    dispatch_response,
    holmes_io,
)

_require = trial._require
_REVISED = (
    "购物车每次多出约 208–394ms 是待核假设。GetCart、EmptyCart 的逐次耗时仍需核对。"
    "现有日志能看到 AddItem 入口，无法确定加购耗时增量"
)


def _plain_answer(message):
    _require(cart_stream._eligible(message) and message.tool_calls is None)
    _require(type(message.content) is str and getattr(message, "reasoning_content", None) is None)
    wire, full, paths = dispatch_response._snapshot(message)
    for view in (wire, full):
        _require(view.get("tool_calls") is None and view.get("reasoning_content") is None)
        _require(type(view["content"]) is str and view["content"] == message.content)
    return wire, full, paths


def _copy(history, message, confirm):
    before = deepcopy(history)
    wire, full, paths = _plain_answer(message)
    draft = cart_write_qualification.preview(before, wire)
    if not draft:
        return message, None
    # Only immutable text crosses the boundary. Coordinates and byte lengths
    # cannot distinguish equal-length edits of different times or statements.
    if confirm(wire["content"], draft.content) is not True:
        return message, draft.summary
    old, expanded, path_ids = _plain_answer(message)
    _require(holmes_io._same_json(before, history) and paths == path_ids)
    _require(holmes_io._same_json(wire, old) and holmes_io._same_json(full, expanded))
    _require(cart_write_qualification.preview(history, wire) == draft and draft.content != wire["content"])
    copy = message.model_copy(deep=True, update={"content": draft.content})
    new, details, nodes = _plain_answer(copy)
    _require(type(copy) is type(message) and paths.isdisjoint(nodes))
    _require(holmes_io._same_json(new, dict(wire, content=draft.content)))
    _require(holmes_io._same_json(details, dict(full, content=draft.content)))
    first, second, ids = _plain_answer(message)
    _require(ids == paths and holmes_io._same_json(first, wire) and holmes_io._same_json(second, full))
    _require(holmes_io._same_json(before, history))
    return copy, draft.summary


class _Reviewed(decision_preview_observer.PreviewObserver):
    """One synthetic test invocation. Never share a choice with another turn."""

    def __init__(self, *args, confirm, **kwargs):
        super().__init__(*args, evidence=True, **kwargs)
        self._confirm = confirm
        self.draft = None
        self.tool_checks = 0

    def inspect_choices(self, response):
        self.draft = None
        super().inspect_choices(response)

    def choose(self, history, message, **options):
        self.draft = None
        original = super().choose(history, message, **options)
        if self.latest and self.latest["state"] == "tools":
            self.tool_checks += 1
            return original
        confirm, self._confirm = self._confirm, None
        if not (
            self.latest
            and self.latest["state"] == "answer"
            and self.cart_write_check
            and not self.alert
            and original is message
            and callable(confirm)
        ):
            return original
        try:
            selected, self.draft = _copy(history, message, confirm)
            return selected
        except Exception:  # noqa: BLE001 - a failed local review keeps the original
            return original


def _comparison(ctx, original, kind, shape, reverse, modes):
    wire = trial._wire(ctx.logs, kind)
    before = trial._answer(kind)
    after = before.replace(trial._GROUP, _REVISED)
    eligible = kind in ("entry", "redirect")
    baseline, original_info = trial._arm(
        ctx, original, wire, kind, shape, reverse, "original", expected_answer=before
    )
    counts = {"original": original_info}
    for mode in modes:
        _require(mode in ("decline", "stale", "accept"))
        stale = mode == "stale"
        confirmed = (before, after)
        if stale:
            confirmed = tuple(text.replace("208–394", "209–395") for text in confirmed)
        reviews = []

        def confirm(source, draft, *, confirmed=confirmed, mode=mode, reviews=reviews):
            reviews.append((source, draft) == confirmed)
            return mode != "decline" and reviews[-1]

        change = eligible and mode == "accept"
        current, info = trial._arm(
            ctx,
            original,
            wire,
            kind,
            shape,
            reverse,
            "review",
            selector=partial(_Reviewed, confirm=confirm),
            expected_answer=after if change else before,
        )
        _require(reviews == ([not stale] if eligible else []))
        _require(holmes_io._same_json(list(baseline[1:]), list(current[1:])))
        old, new = baseline[0], current[0]
        _require(holmes_io._same_json(old[:-1], new[:-1]))
        if change:
            _require(new[-1]["content"] == after and old[-1]["content"] == before != after)
            _require(old[-1]["token_count"] != new[-1]["token_count"])
            restored = dict(new[-1], content=before, token_count=old[-1]["token_count"])
            _require(holmes_io._same_json(restored, old[-1]))
        else:
            _require(holmes_io._same_json(old[-1], new[-1]))
        info.update(checked=1, reviews=len(reviews), changed=int(change))
        counts[mode] = info
    return counts


def reproduce(source, logs_source, cache_source):
    ctx = trial.first._context(source, logs_source, cache_source)
    original = trial.case.loop._compile(source, False)
    modes = ("accept", "decline", "stale")
    totals = {m: Counter() for m in ("original", *modes)}
    layouts = (("together", False), ("together", True), ("serial", False), ("late", False))
    for kind, (shape, reverse) in product(trial._CASES, layouts):
        for key, info in _comparison(ctx, original, kind, shape, reverse, modes).items():
            totals[key].update(info)
    return {
        "version": 1,
        "holmes_ref": trial.log_precision.SHA,
        "dependencies": trial.case.loop._VERSIONS,
        "model_calls": 0,
        "real_investigations": 0,
        "per_arm": totals,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "logs-source", "cache-source", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        result = reproduce(args.source, args.logs_source, args.cache_source)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, sort_keys=True, indent=2, allow_nan=False) + "\n")
        print(json.dumps(result["per_arm"], sort_keys=True))
    except Exception:  # noqa: BLE001 - never echo a simulated response
        parser.exit(2, "Could not verify the reviewed local answers.\n")


if __name__ == "__main__":
    main()
