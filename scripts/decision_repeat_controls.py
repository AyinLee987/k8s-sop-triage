"""Check whether a corrected table read displaces an unchanged later observation.

Fixed replies, pinned local source, real duplicate guard and synthetic printer
snapshots. No external model, live service, archived actions or guard bypass.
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

from scripts import dispatch_stream_controls as control
from scripts import dispatch_stream_retries as retries
from triage import coach_feedback, decision_correction, holmes_io, log_precision

mixed = control.mixed
tables = mixed.tables
_require = control._require


def _batches(group, omit, adopt):
    params = tables._params(group[2])
    late = mixed._call("late", mixed._TABLE, mixed.queries._compact(params) if omit else params)
    return [*control._inputs(group, "follow", adopt), mixed.addresses._assistant(late)]


def _score(adopt, early, late, fresh, positive, reads):
    _require(reads == 4 + int(fresh) and (adopt or fresh))
    _require(positive is (fresh and late))
    return Counter(
        cases=1,
        requests=5,
        query_reads=reads,
        early_complete=int(adopt and early),
        late_fresh=int(fresh),
        late_refused=int(not fresh),
        late_complete=int(positive),
        lost_new=int(not fresh and not early and late),
        stale_after_loss=int(not fresh and early and not late),
        unknown_after_stable=int(not fresh and early == late),
    )


def _verify_guard(guard, adopt, early):
    _require(guard.observed == 4 and guard.latest["turn"] == 4 and guard.latest["state"] == "answer")
    if not adopt:
        _require(guard.position is guard.adopted is guard.evidence is None)
        return
    _require(guard.position == 2)
    _require(
        holmes_io._same_json(
            guard.adopted,
            {"turn": 2, "position": 2, "issued": 4, "kind": "table_fields", "receipt": "nonempty"},
        )
    )
    expected = {
        "scope": "page",
        "state": "complete" if early else "partial",
        "rows": 2,
        "populated": 1 + int(early),
    }
    _require(holmes_io._same_json(guard.evidence, expected))


def _arm(ctx, group, later, omit, reverse, adopt):
    _require(group[0]["kind"] == later[0]["kind"] and tables._params(group[2]) == tables._params(later[2]))
    api = mixed.coach_dispatch._dispatcher(ctx.source)
    reads = []

    def backend(cid, params):
        reads.append(cid)
        if cid == "late":
            # This fixed third request is a printer control, never an offered edit.
            item = later[2]
            _require(params == mixed.queries._compact(tables._params(item)))
            reply = tables._reply(ctx.folder, ctx.template, item)
            tables._check_reply(item, reply)
            return json.dumps(reply)
        return mixed._data(ctx.folder, ctx.template, ctx.jq, group, cid, params, correct=adopt)

    def verify(row, reply, client):
        if row["id"] == "late" and "late" not in reads:
            return retries._refused(row, reply, client)
        return coach_feedback.bound(row, reply, client)

    env, records = control.case.run(
        ctx.program,
        ctx.count,
        "fields" if adopt else "observe",
        api,
        backend,
        _batches(group, omit, False),
        _batches(group, omit, adopt),
        reverse=reverse,
        verify_receipt=verify,
        selector=partial(decision_correction.FieldCorrection, policy="fields" if adopt else None),
    )
    early = group[0]["case"].endswith("_complete")
    late = later[0]["case"].endswith("_complete")
    fresh = "late" in reads
    _require(reads == env.schedule[:4] + (["late"] if fresh else []))
    applied = adopt and group[0]["kind"] == "services"
    _require(control._score(group, "follow", records["follow"], applied) == (applied and early))
    current = fresh and control._score(later, "follow", records["late"], True)
    _verify_guard(env.guard, applied, early)
    if applied:
        note = env.guard.latest["recheck"]
        state = "nonempty" if fresh else "repeat_text"
        expected = {"issued": 5, "turn": 3, "state": state}
        if fresh:
            expected["evidence"] = {
                "scope": "page",
                "state": "complete" if late else "partial",
                "rows": 2,
                "populated": 1 + int(late),
            }
        _require(
            note["source"] == 4 and not note["pending"] and holmes_io._same_json(note["last"], [expected])
        )
    else:
        _require("recheck" not in env.guard.latest)
    return _score(applied, early, late, fresh, current, len(reads)), records


def _pair(ctx, group, later, omit, reverse, totals):
    results = []
    for adopt, policy in ((False, "observe"), (True, "fields")):
        metrics, records = _arm(ctx, group, later, omit, reverse, adopt)
        totals[policy].update(metrics)
        results.append(records)
    before, after = results
    for key in ("columns", "address", "peer"):
        mixed._identical(before[key], after[key])
    mixed._identical(before["late"][0], after["late"][0])
    if group[0]["kind"] == "endpointslices":
        mixed._identical(before["follow"], after["follow"])
    if not omit or group[0]["kind"] == "endpointslices":
        mixed._identical(before["late"], after["late"])
    return results


def reproduce(source, jq, printer, cache_source):
    _require(all(version(k) == v for k, v in control.loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    groups = {}
    for item in tables._load(printer):
        groups.setdefault(item["case"], []).append(item)
    _require(len(groups) == 4)
    ctx = Box(
        source=source,
        count=control.cache.load(cache_source),
        template=tables.table._template(source),
        program=control.loop._compile(source, True, shadow=True),
    )
    summary = {}
    with control.pool.endpoint_controls._verified_jq(jq) as ctx.jq, tables.table._sandbox(jq) as ctx.folder:
        for omit in (False, True):
            schedules = []
            pairs = {}
            for reverse in (False, True):
                totals = {k: Counter() for k in ("observe", "fields")}
                for first, last in product(groups, repeat=2):
                    if groups[first][0]["kind"] != groups[last][0]["kind"]:
                        continue
                    records = _pair(ctx, groups[first], groups[last], omit, reverse, totals)
                    if not reverse:
                        pairs[first, last] = records
                    else:
                        for previous, current in zip(pairs.pop((first, last)), records, strict=True):
                            _require(previous.keys() == current.keys())
                            for key, value in previous.items():
                                mixed._identical(value, current[key])
                schedules.append(totals)
            _require(not pairs and schedules[0] == schedules[1] and schedules[0]["observe"]["cases"] == 8)
            summary["omit_nulls" if omit else "explicit_nulls"] = schedules[0]
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": control.loop._VERSIONS,
        "counter_source": control.cache.SHA,
        "printer": tables._DIGEST,
        "model_calls": 0,
        "synthetic": True,
        "schedules": ["issued", "reversed"],
        "per_schedule": summary,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("source", "jq", "printer", "cache-source", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        report = reproduce(args.source, args.jq, args.printer, args.cache_source)
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - avoid disclosing tool arguments
        parser.exit(2, "Could not verify repeated table reads.\n")
    print(json.dumps(report["per_schedule"]))


if __name__ == "__main__":
    main()
