"""Repeat both halves of a local port comparison inside the pinned Holmes loop.

Only fixed synthetic choices and controlled changes to fixture port values.
The duplicate check, argument serializer and SDK are used without modification.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from functools import partial
from importlib.metadata import version
from itertools import product
from pathlib import Path
from types import SimpleNamespace as Box
from unittest.mock import patch

from scripts import dispatch_stream_case as case
from scripts import dispatch_stream_retries as retries
from triage import (
    coach_feedback,
    decision_correction,
    holmes_io,
    log_precision,
    turn_replay,
)

loop = case.loop
study = loop.study
_require = loop._require
_SIDES = ("service", "slice")
_WORLDS = tuple(product((0, 1), repeat=2))


def _batch(name, wrapped, omitted):
    msg = study._batch(name, wrapped, True, target=name)
    for row in msg["tool_calls"]:
        key = row["id"]
        row["id"] = "later-" + key
        if key in omitted:
            fn = row["function"]
            params = holmes_io.parse_object(fn["arguments"])
            compact = study.window.controls.queries._compact(params)
            _require(compact != params)
            fn["arguments"] = json.dumps(compact)
    return msg


def _reader(ctx, state, wrapped, correct):
    fixture, objects = study._world(ctx.name, "aligned", 3)
    service, slice_port = state
    spec = fixture["services"][0][0]["spec"]["ports"][0]
    port = objects[1]["ports"][0]
    _require(spec["targetPort"] == port["port"])
    spec["targetPort"] += service
    port["port"] += slice_port
    return study._backend(ctx, fixture, objects, wrapped, correct, ctx.name if correct else None)[0]


def _arm(ctx, early, late, wrapped, reverse, omitted, adopt):
    api = study.window.controls.coach_dispatch._dispatcher(ctx.source)
    first = _reader(ctx, early, wrapped, adopt)
    second = _reader(ctx, late, wrapped, True)
    reads = []

    def backend(cid, params):
        reads.append(cid)
        if cid.startswith("later-"):
            return second(cid.removeprefix("later-"), params)
        return first(cid, params)

    def verify(row, reply, client):
        label = row["id"]
        if label == "entry":
            state, text = turn_replay.visible_body(loop._ARGS, reply, loop._LOG)
            result = client["result"]
            return (
                state == "verified"
                and text == result["data"]
                and result["status"] == "success"
                and client["tool_name"] == loop._LOG
                and client["tool_call_id"] == reply["tool_call_id"] == label
                and holmes_io._same_json(result["params"], loop._ARGS)
            )
        if label.startswith("later-") and label not in reads:
            return retries._refused(row, reply, client, label=label)
        return coach_feedback.bound(row, reply, client)

    def fetch(params):
        _require(holmes_io._same_json(params.model_dump(), loop._ARGS))
        text, positions = study.caller.cart.logs_trial._render(ctx.logs, ctx.lines, loop._ARGS, "open")
        _require(len(positions) == 39)
        reads.append("entry")
        return api.structured_type(status="success", params=loop._ARGS, data=text, return_code=0)

    question = study._batch(ctx.name, wrapped, False)
    expected = study._batch(ctx.name, wrapped, True, target=ctx.name) if adopt else question
    late_batch = _batch(ctx.name, wrapped, omitted)
    logging = api.invoke.__self__.tool_executor.get_tool_by_name(loop._LOG)
    with patch.object(logging._toolset, "fetch_pod_logs", fetch):
        env, records = case.run(
            ctx.program,
            ctx.count,
            "fields" if adopt else "observe",
            api,
            backend,
            [loop._log_call(), question, late_batch],
            [loop._log_call(), expected, late_batch],
            reverse=reverse,
            verify_receipt=verify,
            selector=partial(decision_correction.FieldCorrection, policy="fields" if adopt else None),
        )
    _require(not api.counts.errors and not api.counts.backend_calls)
    _require(len(env.schedule) == 5 and reads[:3] == env.schedule[:3])
    _require(reads == [k for k in env.schedule if k in reads])
    fresh = tuple("later-" + s in reads for s in _SIDES)
    _require(env.guard.observed == 4 and env.guard.latest["state"] == "answer")
    return env.guard, records, fresh


def _verdict(world):
    return "matched" if world[0] == world[1] else "different"


def _check_comparison(note, world, turn):
    expected = {
        "turn": turn,
        "visible_from": turn + 1,
        "state": _verdict(world),
        "mapping_differs": bool(world[0]),
        "selector_differs": False,
        "ready_addressed_rows": 1,
        "matched_rows": int(world[0] == world[1]),
        "different_rows": int(world[0] != world[1]),
    }
    _require(holmes_io._same_json({key: note.get(key) for key in expected}, expected))


def _score(early, late, fresh):
    # Only for a hypothetical reuse policy. These hidden fixture values
    # must never become evidence for the observer under test.
    fallback = tuple(b if seen else a for a, b, seen in zip(early, late, fresh, strict=True))
    return Counter(
        cases=1,
        backend_reads=3 + sum(fresh),
        both_fresh=int(all(fresh)),
        one_fresh=int(sum(fresh) == 1),
        neither_fresh=int(not any(fresh)),
        stale_value_if_reused=int(fallback != late),
        wrong_state_if_reused=int(_verdict(fallback) != _verdict(late)),
        false_match_if_reused=int(_verdict(fallback) == "matched" and _verdict(late) == "different"),
        false_difference_if_reused=int(_verdict(fallback) == "different" and _verdict(late) == "matched"),
    )


def _pair(ctx, early, late, wrapped, reverse, omitted):
    base, original, before = _arm(ctx, early, late, wrapped, reverse, omitted, False)
    guard, changed, after = _arm(ctx, early, late, wrapped, reverse, omitted, True)
    _require(before == ("service" not in omitted, True))
    _require(after == tuple(side not in omitted for side in _SIDES))
    case.mixed._identical(original["entry"], changed["entry"])
    case.mixed._identical(original["service"], changed["service"])
    _require(base.comparison is base.adopted is None and "port_recheck" not in base.latest)
    _require(guard.adopted["kind"] == "caller_ports" and guard.adopted["receipt"] == "nonempty")
    _check_comparison(guard.comparison, early, 2)
    note = guard.latest["port_recheck"]
    _require(not any(note["pending"].values()))
    last = note["last"]
    _require(last["turn"] == 3 and last["visible_from"] == 4)
    for side, fresh in zip(_SIDES, after, strict=True):
        key = "later-" + side
        _require(holmes_io._same_json(original[key][0], changed[key][0]))
        _require(last[side][0]["state"] == ("nonempty" if fresh else "repeat_text"))
        if fresh:
            case.mixed._identical(original[key], changed[key])
    if all(after):
        _require(last["state"] == "compared")
        _check_comparison(last["comparison"], late, 3)
        expected = {
            "agreement_changed": _verdict(early) != _verdict(late),
            "target_port_changed": early[0] != late[0],
            "target_tuple_changed": early[0] != late[0],
            "slice_names_changed": False,
            "slice_ports_changed": early[1] != late[1],
        }
        _require(holmes_io._same_json(last["changes_from_first"], expected))
    else:
        _require(last["comparison"] is None and last["state"] == "missing_evidence")
        _require("changes_from_first" not in last)
    return before, after


def reproduce(source, logs_source, jq, cache_source):
    _require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    logs = study.caller.cart.logs_trial.pinned._load(logs_source)
    case_name = "quote"
    lines = study.caller.cart.logs_trial.retained._parse(
        logs, study.caller.cart._wire(case_name), study.caller.cart.pages._POD
    )
    ctx = Box(
        name=study.caller._EXPECTED[case_name],
        source=source,
        logs=logs,
        lines=lines,
        template=study.window.controls.queries._templates(source)["jq"],
        program=loop._compile(source, True, shadow=True),
        count=case.cache.load(cache_source),
    )
    results = {}
    with study.window.controls.table._sandbox(jq, query_tools=True) as ctx.folder:
        for omitted in ((), ("service",), ("slice",), _SIDES):
            key = "_".join(omitted) or "neither"
            totals = {"observe": Counter(), "fields": Counter()}
            for early, late in product(_WORLDS, repeat=2):
                schedules = []
                for reverse in (False, True):
                    before, after = _pair(ctx, early, late, False, reverse, omitted)
                    schedules.append((before, after))
                    totals["observe"].update(_score(early, late, before))
                    totals["fields"].update(_score(early, late, after))
                _require(schedules[0] == schedules[1])
            results[key] = totals
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": loop._VERSIONS,
        "counter_source": case.cache.SHA,
        "synthetic": True,
        "model_calls": 0,
        "omitted_nulls": results,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for label in ("source", "logs-source", "jq", "cache-source", "out"):
        parser.add_argument("--" + label, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        data = reproduce(args.source, args.logs_source, args.jq, args.cache_source)
        payload = json.dumps(data, indent=2, sort_keys=True, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(payload + "\n")
    except Exception:  # noqa: BLE001 - never surface raw SDK messages or fixture parameters
        parser.exit(2, "Could not verify paired port repeats.\n")
    print(
        json.dumps(
            {
                key: {arm: value["both_fresh"] for arm, value in stats.items()}
                for key, stats in data["omitted_nulls"].items()
            }
        )
    )


if __name__ == "__main__":
    main()
