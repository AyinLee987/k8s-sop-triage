"""Pair the pinned unmodified and observer-only Holmes loops with local unsigned completions."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from copy import deepcopy
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace as Box

from scripts import cart_stream_cache as cache
from scripts import cart_stream_dispatch as loop
from triage import dispatch_budget, dispatch_shadow, holmes_io, log_precision


class _Profile(cache.Profile):
    def __init__(self, count):
        super().__init__("combined", count)
        self.observer = None
        self.issued = []

    def _capture(self, *args, **kwargs):
        loop._require(self.observer is None)
        self.observer = dispatch_shadow.ShadowStream(*args, **kwargs)
        return self.observer

    def bind(self, env, host):
        super().bind(env, host)
        env["_new_observer"] = self._capture

    def emit(self, messages, *args):
        event = super().emit(messages, *args)
        self.history = messages
        self.issued.append(deepcopy(messages))
        return event

    def visible(self, message):
        # Pinned Holmes appends these two flags *after* its last count. Verify
        # that the cache still matches the exact pre-pause body. loop._verify
        # checks both markers, display, token issuer arguments and non-dispatch.
        for call in message.get("tool_calls") or ():
            if "pending_approval" not in call:
                continue
            loop._require(call["pending_approval"] is True and call["approval_token"] == "synthetic-only")
            previous = deepcopy(message)
            (item,) = [c for c in previous["tool_calls"] if c["id"] == call["id"]]
            del item["pending_approval"], item["approval_token"]
            super().visible(previous)
            return {k: v for k, v in message.items() if k != "token_count"}
        return super().visible(message)


def _pair(programs, count, session, logs, lines, mode, split, wrapped, reverse, pause):
    controls = []
    for active in (False, True):
        profile = _Profile(count)
        counts = loop._exercise(
            {True: programs[active]},
            session,
            logs,
            lines,
            mode,
            wrapped,
            reverse,
            "approval" if pause else "held",
            split=split,
            profile=profile,
            keep_original=True,
        )
        loop._require(not counts["changed"] and counts["approvals"] == int(pause))
        loop._require(profile.emissions == (4 if pause else 5))
        controls.append((counts, profile))
    (before, baseline), (after, watched) = controls
    loop._require(before == after and baseline.observer is None)
    loop._require(holmes_io._same_json(baseline.issued, watched.issued))
    loop._require(holmes_io._same_json(baseline.history, watched.history))
    observer = watched.observer
    loop._require(observer is not None)
    loop._require(observer.observed == 2 and observer.candidates == 1 and observer.position is None)
    expected = dispatch_budget.Opportunity("candidate", 2, 1 if wrapped else 2, "caller_ports")
    loop._require(observer.first == observer.isolated == dict.fromkeys(dispatch_budget.POLICIES, expected))
    return after


def reproduce(source, logs_source, jq, cache_source):
    loop._require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    loop._require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    study = loop.study
    template = study.window.controls.queries._templates(source)["jq"]
    api = study.window.controls.coach_dispatch._dispatcher(source)
    logs = study.caller.cart.logs_trial.pinned._load(logs_source)
    count = cache.load(cache_source)
    programs = {active: loop._compile(source, active, shadow=active) for active in (False, True)}
    totals = {"pause": Counter(), "direct": Counter()}
    with study.window.controls.table._sandbox(jq, query_tools=True) as folder:
        for case in study._CASES:
            lines = study.caller.cart.logs_trial.retained._parse(
                logs, study.caller.cart._wire(case), study.caller.cart.pages._POD
            )
            session = Box(api=api, folder=folder, template=template, name=study.caller._EXPECTED[case])
            for mode in ("aligned", "slice_port"):
                for split in (False, True):
                    for wrapped in (False, True):
                        for reverse in (False, True):
                            for pause in (False, True):
                                counts = _pair(
                                    programs, count, session, logs, lines, mode, split, wrapped, reverse, pause
                                )
                                totals["pause" if pause else "direct"].update(counts)
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": loop._VERSIONS,
        "counter_source": cache.SHA,
        "model_calls": 0,
        "matched_per_arm": totals,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("source", "logs-source", "jq", "cache-source", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        loop._require(not args.out.exists() and not args.out.is_symlink())
        report = reproduce(args.source, args.logs_source, args.jq, args.cache_source)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    except Exception:  # noqa: BLE001 - never return private tool prints or paths
        parser.exit(2, "Could not verify observation controls.\n")
    print(json.dumps(report["matched_per_arm"]))


if __name__ == "__main__":
    main()
