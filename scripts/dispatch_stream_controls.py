"""Compare a single isolated field or log correction inside the pinned Holmes loop.

Only synthetic requests and checked fixture responses. No credentials, model,
saved queries, networked tools or installed patches.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from functools import partial
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace as Box

from scripts import cart_stream_cache as cache
from scripts import cart_stream_dispatch as loop
from scripts import dispatch_draft_controls as mixed
from scripts import dispatch_pool_controls as pool
from scripts import dispatch_stream_case as case
from triage import (
    decision_correction,
    dispatch_budget,
    field_evidence,
    holmes_io,
    log_precision,
)

_TOPICS = {"retry": "address_field", "log": "quote_log", "follow": "table_fields"}
_ARMS = ("original", "observe", "fields", "all")
_require = loop._require


def _inputs(group, label, adopt):
    first, pending = mixed._inputs(group, correct=adopt)
    pending["tool_calls"] = [r for r in pending["tool_calls"] if r["id"] in ("peer", label)]
    _require([r["id"] for r in pending["tool_calls"]] == ["peer", label])
    return [first, pending]


def _verify_log(row, reply, client, adopt):
    result = client["result"]
    params = mixed.query_review._object(row["function"]["arguments"])
    if not adopt:
        _require(params is None and result["status"] == "error")
        _require(
            mixed.coach_feedback.supports_hint(row, reply, client, mode=mixed.coach_feedback.ARGUMENT_MODE)
        )
        return False
    _require(holmes_io._same_json(params, mixed._SAMPLE))
    state, shown = mixed.turn_replay.visible_body(params, reply, mixed._LOG)
    _require(state == "verified" and shown == result["data"] and "synthetic log line" in shown)
    _require(result["status"] == "success" and result["params"] == mixed._SAMPLE)
    return True


def _score(group, label, record, adopt):
    if label == "log":
        return _verify_log(*record, adopt)
    result = record[2]["result"]
    _require(result["status"] == "success")
    data = holmes_io.parse_object(result["data"])
    if label == "retry":
        _require(bool(data["stderr"]) != adopt)
        count = sum(len(row["peers"]) for row in data["results"])
        _require(count == (4 if adopt else 0))
        return count > 0
    _require(label == "follow" and data["count"] == 2)
    complete = mixed.tables._target(group[0]["kind"], data)
    _require(complete == (adopt and group[0]["case"].endswith("_complete")))
    return complete


def _decision(observer, policy, kind, adopt, *, withheld=False):
    if policy == "original":
        _require(observer is None)
        return
    if withheld:
        _require(observer.observed == 2 and observer.candidates == 0)
        _require(observer.first == observer.isolated == {} and observer.position is None)
        return
    expected = dispatch_budget.Opportunity("candidate", 2, 2, kind)
    keys = ("all",) if kind == "quote_log" else ("fields", "all")
    _require(observer.observed == 2 and observer.candidates == 1)
    _require(observer.first == observer.isolated == dict.fromkeys(keys, expected))
    _require(observer.position == (2 if adopt else None))


def _receipt(guard, kind, adopt):
    _require(guard.observed == 3 and guard.latest["state"] == "answer" and guard.latest["turn"] == 3)
    _require(guard.position == (2 if adopt else None))
    expected = {"turn": 2, "position": 2, "issued": 4, "kind": kind, "receipt": "nonempty"}
    _require(holmes_io._same_json(guard.adopted, expected if adopt else None))


def _arm(ctx, group, label, reverse, policy, *, decision_guard=False):
    withheld = label == "follow" and group[0]["kind"] == "endpointslices"
    adopt = not withheld and (policy == "all" or (policy == "fields" and label != "log"))
    selector = None
    if decision_guard:
        _require(policy in ("observe", "fields"))
        selector = partial(decision_correction.FieldCorrection, policy=policy if policy == "fields" else None)
    before = _inputs(group, label, False)
    expected = _inputs(group, label, adopt)
    reads = []

    def backend(cid, params):
        reads.append(cid)
        return mixed._data(ctx.folder, ctx.template, ctx.jq, group, cid, params, correct=adopt)

    api = pool.coach_dispatch._dispatcher(ctx.source, with_log_line=True)
    envelope, records = case.run(
        ctx.programs[policy != "original"],
        ctx.count,
        policy,
        api,
        backend,
        before,
        expected,
        reverse=reverse,
        selector=selector,
    )
    if decision_guard:
        _receipt(envelope.guard, _TOPICS[label], adopt)
    else:
        _decision(envelope.guard, policy, _TOPICS[label], adopt, withheld=withheld)
    _require(reads == [k for k in envelope.schedule if k != "log"])
    _require(api.counts.backend_calls == int(label == "log" and adopt))
    _require(len(records) == 4 and holmes_io._same_json(before, _inputs(group, label, False)))
    success = _score(group, label, records[label], adopt)
    if decision_guard and label == "retry":
        summary = field_evidence.addresses(*records[label][:2])
        expected_ips = {"scope": "slices", "state": "complete", "rows": 2, "populated": 2}
        _require(summary == (expected_ips if adopt else {"state": "unverified"}))
        _require(envelope.guard.evidence == (expected_ips if adopt else None))
    if decision_guard and label == "follow":
        # The fixture identifies an object before either arm is run. Neither
        # its row position nor a value in another row supplies its identity.
        target = "frontend" if group[0]["kind"] == "services" else "edge-a"
        pair = records[label][:2]
        page = field_evidence.table(*pair)
        _require(envelope.guard.evidence == (page if adopt else None))
        obj = field_evidence.table(*pair, target=target)
        if adopt:
            _require(
                page
                == {
                    "scope": "page",
                    "rows": 2,
                    "populated": 1 + int(success),
                    "state": "complete" if success else "partial",
                }
            )
            _require(
                obj
                == {
                    "scope": "object",
                    "rows": 1,
                    "populated": int(success),
                    "state": "complete" if success else "missing",
                }
            )
        else:
            _require(page == obj == {"state": "unverified"})
    counts = Counter(
        cases=1,
        requests=len(records),
        query_reads=len(reads),
        log_reads=api.counts.backend_calls,
        corrected=int(adopt),
        evidence=int(success),
        target_reply_bytes=len(records[label][1]["content"].encode("utf8")),
    )
    if decision_guard:
        received = bool(envelope.guard.adopted)
        if not received:
            _require(envelope.guard.evidence is None)
        counts.update(
            nonempty_receipts=int(received), nonempty_without_evidence=int(received and not success)
        )
    return counts, records, envelope.history


def _compare(ctx, group, label, reverse, totals):
    results = {}
    for policy in _ARMS:
        values, records, history = _arm(ctx, group, label, reverse, policy)
        totals[policy][_TOPICS[label]].update(values)
        results[policy] = (records, history)
    mixed._identical(results["original"], results["observe"])
    mixed._identical(results["fields"], results["original" if label == "log" else "all"])
    for key in ("columns", "address", "peer"):
        mixed._identical(results["original"][0][key], results["all"][0][key])
    if "decision_fields" in totals:
        for policy in ("observe", "fields"):
            values, records, history = _arm(ctx, group, label, reverse, policy, decision_guard=True)
            mixed._identical(results[policy], (records, history))
            name = "decision_" + policy
            totals[name][_TOPICS[label]].update(values)
            results[name] = records, history
    return {k: v[0] for k, v in results.items()}


def reproduce(source, jq, printer, cache_source, *, field_correction=False):
    arms = _ARMS + (("decision_observe", "decision_fields") if field_correction else ())
    _require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    groups = {}
    for item in mixed.tables._load(printer):
        groups.setdefault(item["case"], []).append(item)
    _require(len(groups) == 4)
    ctx = Box(
        source=source,
        count=cache.load(cache_source),
        template=mixed.tables.table._template(source),
        programs={b: loop._compile(source, b, shadow=b) for b in (False, True)},
    )
    summary = []
    pairs = {}
    with pool.endpoint_controls._verified_jq(jq) as ctx.jq, mixed.tables.table._sandbox(jq) as ctx.folder:
        for reverse in (False, True):
            totals = {k: {v: Counter() for v in _TOPICS.values()} for k in arms}
            for key, group in groups.items():
                for label in _TOPICS:
                    receipts = _compare(ctx, group, label, reverse, totals)
                    if not reverse:
                        pairs[key, label] = receipts
                    else:
                        old = pairs.pop((key, label))
                        for arm in arms:
                            for cid, record in receipts[arm].items():
                                mixed._identical(record, old[arm][cid])
            summary.append(totals)
    _require(not pairs and summary[0] == summary[1])
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": loop._VERSIONS,
        "counter_source": cache.SHA,
        "printer": mixed.tables._DIGEST,
        "model_calls": 0,
        "schedules": ["issued", "reversed"],
        "per_schedule": summary[0],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("source", "jq", "printer", "cache-source", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--field-correction", action="store_true", help="also check the per-decision guard")
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        options = {"field_correction": True} if args.field_correction else {}
        data = reproduce(args.source, args.jq, args.printer, args.cache_source, **options)
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - keep tool output and paths out of diagnostics
        parser.exit(2, "Could not verify isolated change controls.\n")
    print(
        json.dumps(
            {arm: sum(row["evidence"] for row in rows.values()) for arm, rows in data["per_schedule"].items()}
        )
    )


if __name__ == "__main__":
    main()
