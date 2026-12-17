"""Two scheduled synthetic queries with a state transition between calls.

No stored actions, live tools or model responses. Preserve the pinned duplicate
check as-is. Never change a request to force a retry past the check.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from itertools import product
from pathlib import Path
from types import SimpleNamespace as Box

from scripts import cart_stream_cache as cache
from scripts import cart_stream_dispatch as loop
from scripts import dispatch_draft_controls as mixed
from scripts import dispatch_stream_case as case
from scripts import query_argument_controls as queries
from triage import (
    coach_feedback,
    dispatch_budget,
    holmes_io,
    log_precision,
    log_retry,
    query_arguments,
    tool_evidence,
)

_require = loop._require
_ARMS = ("original", "observe", "fields", "all")


def _requests(kind, omit, repaired):
    params = queries._params(kind)
    name = queries._TOOL[kind]
    early = mixed._call("early", name, params)
    if not repaired:
        early["function"]["arguments"] = queries._broken(kind)
    late = mixed._call("late", name, queries._compact(params) if omit else params)
    return [mixed.addresses._assistant(row) for row in (early, late)]


def _refused(row, reply, client, *, label="late"):
    name = row["function"]["name"]
    params = holmes_io.parse_object(row["function"]["arguments"])
    result = client["result"]
    issue, body = tool_evidence.unpack(reply["content"], params, row["id"], name, require_echo=True)
    return (
        not issue
        and body == log_retry.REPEAT_TEXT + ":\n\n"
        and row["id"] == reply["tool_call_id"] == client["tool_call_id"] == label
        and name == reply["name"] == client["tool_name"]
        and all(tool_evidence.agrees_with_error(e, log_retry.REPEAT_TEXT) for e in (reply, client, result))
        and result["status"] == "error"
        and result["error"] == log_retry.REPEAT_TEXT
        and result.get("data") in (None, "")
        and holmes_io._same_json(result["params"], params)
    )


def _match(record, kind, positive):
    _require(coach_feedback.bound(*record))
    data = holmes_io.parse_object(record[2]["result"]["data"])
    if kind == "table":
        expected = ["north Pending"] if positive else []
        _require(holmes_io._same_json(data["rows"], expected))
        return bool(data["rows"])
    expected = [{"name": "north", "phase": "Pending" if positive else None}]
    _require(holmes_io._same_json(data["results"], expected))
    return data["results"][0]["phase"] == "Pending"


def _arm(ctx, kind, omit, early, late, policy):
    repair = policy == "all"
    blocked = omit and repair
    api = mixed.coach_dispatch._dispatcher(ctx.source)
    actions = []
    reads = []

    def backend(label, params):
        actions.append(label)
        if label == "late" or repair:
            _require(holmes_io._same_json(params, queries._compact(queries._params(kind))))
            reads.append(label)
        else:
            _require(params == {})
        return queries._reply(
            ctx.folder, ctx.templates[kind], kind, params, early if label == "early" else late
        )

    def verify(row, reply, client):
        if row["id"] == "early" and not repair:
            return query_arguments.confirmed(row, reply, client)
        if row["id"] == "late" and blocked:
            return _refused(row, reply, client)
        return coach_feedback.bound(row, reply, client)

    env, records = case.run(
        ctx.programs[policy != "original"],
        ctx.count,
        policy,
        api,
        backend,
        _requests(kind, omit, False),
        _requests(kind, omit, repair),
        reverse=False,
        verify_receipt=verify,
    )
    _require(actions == (["early"] if blocked else ["early", "late"]))
    _require(reads == ((["early"] if repair else []) + ([] if blocked else ["late"])))
    if env.guard is None:
        _require(policy == "original")
    else:
        hit = dispatch_budget.Opportunity("candidate", 1, 1, "quote_" + kind)
        _require(env.guard.first == env.guard.isolated == {"all": hit})
        _require(env.guard.position == (1 if repair else None))
    start, end = records["early"], records["late"]
    if blocked:
        _require(holmes_io._same_json(start[2]["result"]["params"], end[2]["result"]["params"]))
    before = repair and _match(start, kind, early)
    current = not blocked and _match(end, kind, late)
    return Counter(
        cases=1,
        requests=2,
        entered=len(actions),
        resource_reads=len(reads),
        early_positive=int(before),
        refused=int(blocked),
        fresh=int(not blocked),
        current_positive=int(current),
        missed_new=int(not early and late and not current),
        prior_only_after_loss=int(before and not late and blocked),
    ), (env.history, records)


def _compare(ctx, kind, omit, early, late, totals):
    raw = {}
    for policy in _ARMS:
        metrics, raw[policy] = _arm(ctx, kind, omit, early, late, policy)
        totals[policy].update(metrics)
    mixed._identical(raw["original"], raw["observe"])
    mixed._identical(raw["original"], raw["fields"])
    # Retry bytes are fixed before either branch and not selected by the policy.
    mixed._identical(raw["original"][1]["late"][0], raw["all"][1]["late"][0])


def reproduce(source, jq, cache_source):
    _require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    ctx = Box(
        source=source,
        count=cache.load(cache_source),
        templates=queries._templates(source),
        programs={b: loop._compile(source, b, shadow=b) for b in (False, True)},
    )
    totals = {}
    with queries.table._sandbox(jq, query_tools=True) as ctx.folder:
        for omit in (False, True):
            group = {arm: Counter() for arm in _ARMS}
            for kind in ("table", "jq"):
                for early, late in product((False, True), repeat=2):
                    _compare(ctx, kind, omit, early, late, group)
            totals["omit_nulls" if omit else "explicit_nulls"] = group
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": loop._VERSIONS,
        "counter_source": cache.SHA,
        "model_calls": 0,
        "schedules": totals,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("source", "jq", "cache-source", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        data = reproduce(args.source, args.jq, args.cache_source)
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - suppress synthetic transcripts and paths
        parser.exit(2, "Could not verify paired query retries.\n")
    print(json.dumps({key: bucket["all"] for key, bucket in data["schedules"].items()}))


if __name__ == "__main__":
    main()
