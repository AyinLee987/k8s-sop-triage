"""Compare equivalent and incomplete jq projections with exact-argument deduplication.

Only planned reads are dispatched. Fixed-order alternatives reuse the same
verified call payloads and project their costs, never an execution count.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import service_decision_dispatch as trial
from scripts import service_pair_controls as controls
from triage import coach_feedback, holmes_io, service_decision, turn_replay

_SERVICE = ".items[] | {name:.metadata.name,selector:.spec.selector"
_SLICE = (
    '.items[] | {svc:.metadata.labels["kubernetes.io/service-name"],'
    "members:[.endpoints[]? | {addresses:.addresses,ready:.conditions.ready}]"
)
# All four expressions differ from the fixed drafts. Only earlier direct
# projections of ports have the complete tuple for this side.
_FIELDS = {
    "service_full": ("service", _SERVICE + ",ports:.spec.ports}"),
    "service_partial": ("service", _SERVICE + "}"),
    "slice_full": ("slice", _SLICE + ",ports:.ports}"),
    "slice_partial": ("slice", _SLICE + "}"),
}
_PREFIXES = {
    **{key: (key,) for key in _FIELDS},
    "missing_service_ports": ("service_partial", "slice_full"),
    "missing_slice_ports": ("service_full", "slice_partial"),
}
_CONTROLS = {"service_first_estimate": trial._SIDES, "slice_first_estimate": trial._SIDES[::-1]}


def _require(ok):
    if not ok:
        raise ValueError("unexpected alternative Service projection")


def _initial(api, folder, template, name, key, fixtures, *, omit_null_selectors=False):
    side, expr = _FIELDS[key]
    kind = trial._KINDS[side]
    fixed = controls._fixed(name, kind)
    args = {**fixed, "jq_expr": expr}
    _require(not holmes_io._same_json(args, fixed))
    pages = fixtures[kind]
    expected = trial._rows(side, pages)
    if key.endswith("_partial"):
        for row in expected:
            del row["ports"]

    def output(params):
        _require(holmes_io._same_json(params, controls.queries._compact(args)))
        return controls.paged.reply(folder, template, args, controls._path(name, kind), pages)

    cid = "initial-" + side
    sent = controls.queries._compact(args) if omit_null_selectors else args
    req, reply, saved = controls.paged.dispatch(
        api, args, output, history=[], call_id=cid, omit_null_selectors=omit_null_selectors
    )
    _require(
        req["id"] == cid and req["function"]["name"] == trial._TOOL and coach_feedback.bound(req, reply, saved)
    )
    _require(holmes_io._same_json(holmes_io.parse_object(req["function"]["arguments"]), sent))
    status, body = turn_replay.visible_body(sent, reply, trial._TOOL)
    _require(status == "verified" and holmes_io._same_json(holmes_io.parse_object(body)["results"], expected))
    return req, reply, saved


def _complete(keys):
    return {_FIELDS[key][0] for key in keys if key.endswith("_full")}


def _check(summary, keys, budget, *, linked=False):
    full = _complete(keys)
    missing = [side for side in trial._SIDES if side not in full]
    selected = missing[:budget]
    before = [_FIELDS[key][0] for key in keys]
    if linked:
        full.update(selected)
    evidence = {side: [] for side in trial._SIDES}
    for i, side in enumerate(before + (selected if linked else []), 1):
        turn = 1 if i <= len(before) else 2
        evidence[side].append({"issued": i, "turn": turn, "visible_from": turn + 1})
    ready = None
    if "service" in full and evidence["slice"]:
        ready = int("slice" in full)
    rest = [side for side in trial._SIDES if side not in full]
    expected = {
        "selector": "matches" if evidence["service"] else "unknown",
        "mapping": "verified" if "service" in full else "incomplete" if evidence["service"] else "no_service",
        "need": "matched" if not rest else rest[0] if len(rest) == 1 else "both",
        "target_ready": ready,
        "evidence": evidence,
        "slice_basis": evidence["slice"][-1]["issued"] if evidence["slice"] else None,
        "selected": selected,
        "deferred": missing[budget:],
        "pending": [],
        "already_issued": [],
        "unverified": [],
    }
    _require(summary is not None and holmes_io._same_json({k: summary[k] for k in expected}, expected))


def _stats(calls, sides, full, matched):
    args = sum(len(q["function"]["arguments"].encode("utf8")) for q, _, _ in calls)
    replies = sum(len(r["content"].encode("utf8")) for _, r, _ in calls)
    return {
        "cases": 1,
        "additional_calls": len(calls),
        "repeated_complete_side": sum(s in full for s in sides),
        "arguments_bytes": args,
        "reply_bytes": replies,
        "extra_bytes": args + replies,
        "matched": int(matched),
        "review": int(not matched),
    }


def _run(name, keys, initial, emit):
    previous = [initial[k] for k in keys]
    history = trial._messages(previous, reverse=True)
    receipts = [saved for _, _, saved in previous]
    original = deepcopy(history)
    cache = {}
    rows = {}
    for budget in (1, 2):
        plan = service_decision.preview(history, name, budget=budget)
        _require(plan and holmes_io._same_json(original, history))
        _check(plan.summary, keys, budget)
        sides = plan.summary["selected"]
        _require(holmes_io._same_json(list(plan.queries), [trial._draft(name, side) for side in sides]))
        # Parallel calls see the same prior receipts. Only identical requests
        # with this same decision prefix may reuse their lower-budget dispatch.
        for side in sides:
            if side not in cache:
                cache[side] = emit(side, deepcopy(receipts))
        calls = [cache[side] for side in sides]
        extra = trial._messages(calls, reverse=True)
        frozen = deepcopy(extra)
        view = service_decision.link(history, name, extra, budget=budget)
        _require(holmes_io._same_json(frozen, extra) and holmes_io._same_json(original, history))
        _check(view, keys, budget, linked=True)
        rows[str(budget)] = _stats(calls, sides, _complete(keys), trial._outcome(view) == "matched")
    return rows


def _estimates(initial, keys, fixed, budget):
    # Compare full JSON arguments, independently of the semantic reader.
    issued = [holmes_io.parse_object(initial[k][0]["function"]["arguments"]) for k in keys]
    full = _complete(keys)
    rows = {}
    for label, order in _CONTROLS.items():
        sides = []
        for side in order:
            params = holmes_io.parse_object(fixed[side][0]["function"]["arguments"])
            if not any(holmes_io._same_json(params, prior) for prior in issued):
                sides.append(side)
        _require(len(sides) == 2)
        sides = sides[:budget]
        rows[label] = _stats([fixed[s] for s in sides], sides, full, len(full.union(sides)) == 2)
    return rows


def _totals():
    return {str(n): {strategy: Counter() for strategy in ("planned", *_CONTROLS)} for n in (1, 2)}


def experiment(api, folder, template, *, omit_null_selectors=False):
    totals = _totals()
    cohorts = {"single": _totals(), "paired": _totals()}
    profiles = {key: _totals() for key in _PREFIXES}
    counts = Counter()
    for name in controls._PORTS:
        fixtures = controls._fixtures(name, "aligned")
        initial = {
            key: _initial(api, folder, template, name, key, fixtures, omit_null_selectors=omit_null_selectors)
            for key in _FIELDS
        }
        counts["initial_calls"] += len(initial)
        fixed = {}

        def emit(side, history, *, name=name, fixtures=fixtures, fixed=fixed):
            pages = fixtures[trial._KINDS[side]]
            call = trial._dispatch(api, folder, template, name, side, pages, history)
            counts["followup_calls"] += 1
            # No fixture query is needed just to estimate baseline size.
            # Verify that changing the prior history did not change the visible payload.
            _require(holmes_io._same_json(list(call[:2]), list(fixed.setdefault(side, call)[:2])))
            return call

        results = {key: _run(name, keys, initial, emit) for key, keys in _PREFIXES.items()}
        _require(set(fixed) == set(trial._SIDES))
        for key, keys in _PREFIXES.items():
            cohort = cohorts["single" if len(keys) == 1 else "paired"]
            for budget, planned in results[key].items():
                for strategy, row in {
                    "planned": planned,
                    **_estimates(initial, keys, fixed, int(budget)),
                }.items():
                    for bucket in (totals, cohort, profiles[key]):
                        bucket[budget][strategy].update(row)
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": controls.upstream.SHA,
        "jq_version": controls.endpoint_controls._VERSION,
        "summary": {
            **({"omitted_null_selectors": True} if omit_null_selectors else {}),
            "services": len(controls._PORTS),
            "prefixes": len(_PREFIXES),
            "model_calls": 0,
            **counts,
            "dispatches": sum(counts.values()),
            "by_budget": totals,
        },
        "cohorts": cohorts,
        "profiles": profiles,
    }


def reproduce(source, jq, *, omit_null_selectors=False):
    template = controls.queries._templates(source)["jq"]
    api = controls.coach_dispatch._dispatcher(source)
    with controls.table._sandbox(jq, query_tools=True) as folder:
        return experiment(api, folder, template, omit_null_selectors=omit_null_selectors)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "jq", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument(
        "--omit-null-selectors", action="store_true", help="Omit unused selectors on initial requests"
    )
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh output path")
    try:
        result = reproduce(args.source, args.jq, omit_null_selectors=args.omit_null_selectors)
        encoded = json.dumps(result, allow_nan=False, sort_keys=True, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(encoded)
    except Exception:  # noqa: BLE001 - never emit local paths or upstream errors
        parser.exit(2, "Could not verify alternative Service projections.\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
