"""One synthetic quote repair followed by a separately scheduled log request.

Exercise the pinned stream, dispatcher, serializer and safeguard without changing
the later request in response to a refusal. Keep fixture state out of the observer.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from copy import deepcopy
from functools import partial
from importlib.metadata import version
from itertools import product
from pathlib import Path
from types import SimpleNamespace as Box
from unittest.mock import patch

from scripts import dispatch_stream_case as case
from scripts import dispatch_stream_retries as retries
from scripts import log_stages_repro as pages
from triage import (
    coach_feedback,
    holmes_io,
    log_correction,
    log_precision,
    turn_replay,
)

loop = case.loop
_require = loop._require


class _Observe(log_correction.LogCorrection):
    """Retain the public notices for assertions in this fixed two-attempt fixture."""

    def __init__(self, *args, adopt, batched=False, **kwargs):
        policy = "quote_log_batch" if batched else "quote_log"
        super().__init__(*args, policy=policy if adopt else None, **kwargs)
        self.notes = []

    @property
    def source(self):
        return self.adopted["issued"] if self.adopted else None

    def _observe(self, history, message):
        super()._observe(history, message)
        if self.latest and self.adopted:
            self.notes.append(self.latest.get("log_recheck"))


def _peer_filter(params):
    # "ok" also matches the field name "took_ms" in a request completion.
    return "irrelevant" if params.get("filter") == "request complete" else "ok"


def _requests(params, omit, adopt, *, position=None):
    early = case.mixed._call("early", loop._LOG, params)
    if not adopt:
        fn = early["function"]
        value = params["filter"]
        _require(value in ("error", "request complete") and fn["arguments"].count(json.dumps(value)) == 1)
        fn["arguments"] = fn["arguments"].replace(json.dumps(value), value)
    later = {k: v for k, v in params.items() if not omit or k != "exclude_filter"}
    late = case.mixed._call("late", loop._LOG, later)
    batches = [{"role": "assistant", "tool_calls": [r]} for r in (early, late)]
    if position is not None:
        _require(type(position) is int and position in (1, 2))
        peer = case.mixed._call("peer", loop._LOG, {**params, "filter": _peer_filter(params)})
        batches[0]["tool_calls"].insert(2 - position, peer)
    return batches


def _page(logs, positive, *, peer=False):
    return pages.render(
        logs, pages.Case(((250, "error" if positive else "ok"),), include="ok" if peer else "error")
    )


def _arm(ctx, early, late, omit, adopt, *, position=None, reverse=False, before_completion=None, sample=None):
    api = case.mixed.coach_dispatch._dispatcher(ctx.source)
    if sample is not None:
        before, after = sample.first, sample.second
    else:
        before, after = _page(ctx.logs, early), _page(ctx.logs, late)
    scheduled = {"early": before, "late": after}
    if position is not None:
        scheduled["peer"] = sample.peer if sample is not None else _page(ctx.logs, early, peer=True)
        _require(scheduled["peer"][1] != before[1])
    params = before[0]
    _require(holmes_io._same_json(params, after[0]))
    _require(before[1] == ("success" if early else "no_data"))
    _require(after[1] == ("success" if late else "no_data"))
    reads = []

    def backend(*args):
        raise ValueError("unexpected tool")

    def fetch(params):
        label = "early" if "early" not in reads and adopt else "late"
        if position is not None and params.model_dump().get("filter") == scheduled["peer"][0]["filter"]:
            label = "peer"
        target, status, body = scheduled[label]
        _require(holmes_io._same_json(params.model_dump(), target))
        reads.append(label)
        return api.structured_type(status=status, params=target, data=body, return_code=0)

    def verify(row, reply, client):
        label = row["id"]
        if label == "early" and not adopt:
            return coach_feedback.supports_hint(row, reply, client, mode=coach_feedback.ARGUMENT_MODE)
        if label not in reads:
            return retries._refused(row, reply, client)
        result = client["result"]
        target, status, body = scheduled[label]
        args = holmes_io.parse_object(row["function"]["arguments"])
        state, visible = turn_replay.visible_body(args, reply, loop._LOG)
        return (
            state == "verified"
            and visible == body == result["data"]
            and result["status"] == status
            and holmes_io._same_json(result["params"], target)
            and client["tool_call_id"] == reply["tool_call_id"] == label
            and client["tool_name"] == reply["name"] == loop._LOG
        )

    logging = api.invoke.__self__.tool_executor.get_tool_by_name(loop._LOG)
    with patch.object(logging._toolset, "fetch_pod_logs", fetch):
        env, records = case.run(
            ctx.program,
            ctx.count,
            "all" if adopt else "observe",
            api,
            backend,
            _requests(params, omit, False, position=position),
            _requests(params, omit, adopt, position=position),
            reverse=reverse,
            verify_receipt=verify,
            selector=partial(_Observe, adopt=adopt, batched=position is not None),
            before_completion=before_completion,
            answer=sample.answer if sample is not None else "done",
        )
    _require(api.counts.errors == api.counts.warnings == int(not adopt) and not api.counts.backend_calls)
    blocked = "late" not in reads
    _require(
        reads
        == [
            label
            for label in env.schedule
            if label == "peer" or (label == "early" and adopt) or (label == "late" and not blocked)
        ]
    )
    follow = 2 + int(position is not None)
    _require(env.guard.observed == 3 and env.guard.latest["state"] == "answer")
    if adopt:
        _require(env.guard.adopted["receipt"] == ("nonempty" if early else "empty"))
        _require(env.guard.evidence["shown"] == int(early))
        pending, final = env.guard.notes
        _require(pending["pending"] == [follow] and pending["last"] == [])
        _require(final["pending"] == [] and final["source"] == (position or 1))
        (item,) = final["last"]
        expected = "repeat_text" if blocked else "nonempty" if late else "empty"
        _require(item["issued"] == follow and item["turn"] == 2 and item["state"] == expected)
        _require("shown" not in item if blocked else item["shown"] == int(late))
    else:
        _require(not env.guard.notes and env.guard.source is None)
    if sample is not None:
        sample.capture(env)
    return records, blocked, len(reads)


def _measure(early, late, adopt, blocked, reads):
    _require(not blocked or adopt)
    _require(reads == int(adopt) + int(not blocked))
    return Counter(
        cases=1,
        requests=2,
        reads=reads,
        first_pages=int(adopt),
        pending_alerts=int(adopt),
        late_pages=int(not blocked),
        blocked=int(blocked),
        positive_late=int(late and not blocked),
        negative_late=int(not late and not blocked),
        missed_appearance=int(blocked and late and not early),
        missed_disappearance=int(blocked and early and not late),
    )


def _parallel(ctx):
    totals = {"observe": Counter(), "adopt": Counter()}
    for position, omit, early, late in product((1, 2), (False, True), (False, True), (False, True)):
        prior = None
        for reverse in (False, True):
            pair = []
            for key, adopt in (("observe", False), ("adopt", True)):
                records, blocked, reads = _arm(
                    ctx, early, late, omit, adopt, position=position, reverse=reverse
                )
                _require(blocked == (adopt and not omit))
                values = _measure(early, late, adopt, blocked, reads - 1)
                values.update(requests=1, reads=1, peer_pages=1, peer_nonempty=int(not early))
                totals[key].update(values)
                # Use the complete dispatched peer and its visible reply. Latency and
                # internal counters in the client record are not part of either.
                pair.append([records["peer"][0], records["peer"][1], records["late"][0]])
            _require(holmes_io._same_json(*pair))
            if prior is not None:
                _require(holmes_io._same_json(prior, pair))
            prior = pair
    return totals


class _Before:
    """Listen at the input boundary. Never inspect the queued synthetic answer."""

    def __init__(self):
        self.notes = []

    def __call__(self, guard, messages):
        turn = len(self.notes)
        _require(guard.observed == turn and turn < 3)
        _require(sum(m["role"] == "assistant" for m in messages) == turn)
        _require(guard.active and (turn == 0 or guard.latest["state"] == "tools"))
        prior = deepcopy(messages)
        notice = guard.before_completion(messages, compacted=False)
        _require(guard.before_completion(messages, compacted=False) is None)
        _require(holmes_io._same_json(prior, messages))
        self.notes.append(notice)

    def verify(self, position, blocked):
        _require(len(self.notes) == 3 and self.notes[:2] == [None, None])
        gap = self.notes[-1]
        if not blocked:
            _require(gap is None)
            return None
        _require(gap and gap["source"] == position and gap["pending"] == [])
        _require(gap["last"] == [{"issued": 3, "turn": 2, "state": "repeat_text"}])
        _require(len(gap["advice"]) == 1 and "第 2 轮请求 #3" in gap["advice"][0])
        return gap


def _visible(records):
    return {label: [row, reply] for label, (row, reply, _) in records.items()}


def _checkpoint(ctx):
    stats = Counter()
    for position, reverse, early in product((1, 2), (False, True), (False, True)):
        opaque = []
        for late in (False, True):
            for omit in (False, True):
                options = {"position": position, "reverse": reverse}
                args = (ctx, early, late, omit)
                baseline, blocked, reads = _arm(*args, True, **options)
                _require(blocked == (not omit) and reads == 2 + int(omit))
                stats.update(pairs=1, paired_requests=6, baseline_reads=reads)
                for adopt in (True, False):
                    before = _Before()
                    records, refused, cost = _arm(*args, adopt, **options, before_completion=before)
                    _require(refused == (adopt and blocked))
                    note = before.verify(position, refused)
                    stats.update(checked_streams=1, before_calls=len(before.notes), alerts=int(bool(note)))
                    if adopt:
                        _require(cost == reads and holmes_io._same_json(_visible(records), _visible(baseline)))
                        stats.update(observed_reads=cost)
                        if refused:
                            opaque.append([note, _visible(records)])
                            stats.update(changed_behind_refusal=int(early != late))
                        else:
                            stats.update(verified_later=1)
                    else:
                        _require(cost == 2 and note is None)
                        stats.update(no_edit_controls=1, control_requests=3, control_reads=cost)
        # The scheduled but unread page changed, and neither the visible evidence
        # nor the advice is allowed to reveal that hidden value.
        _require(len(opaque) == 2 and holmes_io._same_json(*opaque))
        stats.update(hidden_pairs=1)
    return stats


def _single(ctx):
    groups = {}
    for omit in (False, True):
        totals = {"observe": Counter(), "adopt": Counter()}
        for early, late in product((False, True), repeat=2):
            planned = []
            for key, adopt in (("observe", False), ("adopt", True)):
                records, blocked, reads = _arm(ctx, early, late, omit, adopt)
                _require(blocked == (adopt and not omit))
                totals[key].update(_measure(early, late, adopt, blocked, reads))
                planned.append(records["late"][0])
            _require(holmes_io._same_json(*planned))
        groups["omitted_null" if omit else "explicit_null"] = totals
    return groups


def reproduce(
    source, logs_source, cache_source, *, parallel=False, checkpoint=False, report=False, live_report=False
):
    _require(sum((parallel, checkpoint, report, live_report)) <= 1)
    _require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    ctx = Box(
        source=source,
        logs=pages.pinned._load(logs_source),
        count=case.cache.load(cache_source),
        program=loop._compile(source, True, shadow=True),
    )
    if report or live_report:
        from scripts import decision_log_report

        groups = {"report": decision_log_report.compare(ctx, _arm, _Before, live=live_report)}
    elif checkpoint:
        groups = {"checkpoint": _checkpoint(ctx)}
    else:
        groups = {"parallel": _parallel(ctx)} if parallel else _single(ctx)
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": loop._VERSIONS,
        "counter_source": case.cache.SHA,
        "synthetic": True,
        "model_calls": 0,
        "schedules": groups,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for label in ("source", "logs-source", "cache-source", "out"):
        parser.add_argument("--" + label, type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--report", action="store_true", help="Review a fixed V4 denial against displayed HTTP rows"
    )
    mode.add_argument("--live-report", action="store_true", help="Compare host and archived review coordinates")
    mode.add_argument("--checkpoint", action="store_true", help="Check gap notices before the next response")
    mode.add_argument(
        "--parallel", action="store_true", help="Add one concurrent request with the opposite outcome"
    )
    args = parser.parse_args(argv)
    try:
        data = reproduce(
            args.source,
            args.logs_source,
            args.cache_source,
            parallel=args.parallel,
            checkpoint=args.checkpoint,
            report=args.report,
            live_report=args.live_report,
        )
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - do not emit fixture calls or local paths
        parser.exit(2, "Could not verify paired fixed-window log reads.\n")
    print(json.dumps(data["schedules"]))


if __name__ == "__main__":
    main()
