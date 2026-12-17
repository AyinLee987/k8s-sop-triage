"""Replay explicit Service/EndpointSlice decisions against pinned offline query controls.

Only the adaptive branch dispatches continuations. Both fixed controls
estimate the cost of returning the same fixture pages, before any repeat
suppression by Holmes. A repeated observation contributes no new evidence.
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

from scripts import service_pair_controls as controls
from triage import coach_feedback, holmes_io, service_decision, turn_replay

_KINDS = {"service": "services", "slice": "endpointslices"}
_SIDES = tuple(_KINDS)
_PREFIX = {"none": (), "service": ("service",), "slice": ("slice",), "both": _SIDES}
_TOOL = "kubernetes_jq_query"
_STRATEGIES = ("planned", "fixed_estimate", "deduplicated_estimate")


def _require(ok):
    if not ok:
        raise ValueError("unexpected Service decision control")


def _rows(side, pages):
    """Independent projection. Keep readiness and all ports on their own slice."""
    result = []
    for page in pages:
        for obj in page:
            if side == "service":
                result.append({"name": obj["metadata"]["name"], **obj["spec"]})
            else:
                result.append(
                    {
                        "svc": obj["metadata"]["labels"]["kubernetes.io/service-name"],
                        "members": [
                            {"addresses": e["addresses"], "ready": e["conditions"].get("ready")}
                            for e in obj["endpoints"]
                        ],
                        "ports": [{k: p.get(k) for k in ("name", "protocol", "port")} for p in obj["ports"]],
                    }
                )
    return result


def _draft(name, side):
    return {"name": _TOOL, "arguments": controls._fixed(name, _KINDS[side])}


def _dispatch(api, folder, template, name, side, pages, history):
    kind = _KINDS[side]
    fixed = controls._fixed(name, kind)
    expected = _rows(side, pages)

    def output(params):
        return controls._reply(folder, template, name, kind, pages, params)

    before = deepcopy(history)
    req, reply, saved = controls.paged.dispatch(api, fixed, output, history=history, call_id=side)
    _require(holmes_io._same_json(before, history) and coach_feedback.bound(req, reply, saved))
    _require(req["id"] == side and req["function"]["name"] == _TOOL)
    _require(holmes_io._same_json(holmes_io.parse_object(req["function"]["arguments"]), fixed))
    state, body = turn_replay.visible_body(fixed, reply, _TOOL)
    _require(state == "verified" and holmes_io._same_json(holmes_io.parse_object(body)["results"], expected))
    return req, reply, saved


def _messages(calls, *, reverse=False):
    if not calls:
        return []
    batch = {"role": "assistant", "tool_calls": [req for req, _, _ in calls]}
    return [batch, *[reply for _, reply, _ in (calls[::-1] if reverse else calls)]]


def _expected(control, visible):
    """Use the intervention matrix, independently of the decision or evidence helpers."""
    _, mode, both_need, both_ready = control
    service, slices = "service" in visible, "slice" in visible
    mapping = "no_service" if not service else "different" if mode == "service_target" else "verified"
    selector = "unknown" if not service else "different" if mode == "selector" else "matches"
    if service and slices:
        need = both_need
    elif service:
        need = "slice"
    elif slices and mode != "missing_name":
        need = "service"
    else:
        need = "both"
    return {
        "need": need,
        "mapping": mapping,
        "selector": selector,
        "target_ready": both_ready if service and slices else None,
    }


def _check(summary, expected, prior, selected, deferred, *, linked=False):
    evidence = {side: [] for side in _SIDES}
    for i, side in enumerate((*prior, *(selected if linked else ())), 1):
        turn = 2 if prior and i > len(prior) else 1
        evidence[side].append({"issued": i, "turn": turn, "visible_from": turn + 1})
    fields = {
        "evidence": evidence,
        "slice_basis": evidence["slice"][0]["issued"] if evidence["slice"] else None,
        **expected,
        "selected": list(selected),
        "already_issued": list(prior),
        "pending": [],
        "deferred": list(deferred),
        "unverified": [],
    }
    _require(summary is not None and holmes_io._same_json({k: summary[k] for k in fields}, fields))


def _outcome(state):
    # A selector change can coexist with a matching port on a ready member.
    if state["selector"] == "different":
        return "selector_difference"
    if state["mapping"] == "different":
        return "service_port_difference"
    if state["need"] == "review_difference":
        return "slice_port_difference"
    if (
        state["need"] == "matched"
        and state["selector"] == "matches"
        and state["mapping"] == "verified"
        and state["target_ready"]
    ):
        return "matched"
    return "review"


def _stats(before, after, prior, sides, calls, fixtures):
    args = sum(len(req["function"]["arguments"].encode("utf8")) for req, _, _ in calls)
    replies = sum(len(reply["content"].encode("utf8")) for _, reply, _ in calls)
    result = {
        "cases": 1,
        "additional_calls": len(sides),
        "repeat_calls": sum(s in prior for s in sides),
        "page_reads": sum(len(fixtures[_KINDS[s]]) for s in sides),
        "arguments_bytes": args,
        "reply_bytes": replies,
        "extra_bytes": args + replies,
        "differences": int(after.endswith("_difference")),
        "new_differences": int(after.endswith("_difference") and after != before),
        "review": int(after == "review"),
    }
    for category in ("matched", "selector_difference", "service_port_difference", "slice_port_difference"):
        result[category] = int(after == category)
        result["new_" + category] = int(after == category and before != category)
    return result


def _trial(control, prior, budget, seeds, emit, fixtures):
    name = control[0]
    available = [seeds[s] for s in prior]
    remain = tuple(s for s in _SIDES if s not in prior)
    dedup, deferred = remain[:budget], remain[budget:]
    # Check before any dispatch. The plan receives no scenario or unseen receipt.
    for reverse in (False, True) if len(prior) == 2 else (False,):
        history = _messages(available, reverse=reverse)
        frozen = deepcopy(history)
        plan = service_decision.preview(history, name, budget=budget)
        _require(plan is not None and holmes_io._same_json(frozen, history))
        _check(plan.summary, _expected(control, prior), prior, dedup, deferred)
        selected = tuple(plan.summary["selected"])
        _require(holmes_io._same_json(list(plan.queries), [_draft(name, s) for s in selected]))

    # One new parallel batch. Sibling calls are not earlier observations.
    receipts = [saved for _, _, saved in available]
    fresh = [emit(side, deepcopy(receipts)) for side in selected]
    for side, call in zip(selected, fresh, strict=True):
        _require(holmes_io._same_json(list(call[:2]), list(seeds[side][:2])))
    for reverse in (False, True) if len(selected) == 2 else (False,):
        extra = _messages(fresh, reverse=reverse)
        saved = deepcopy(extra)
        view = service_decision.link(history, name, extra, budget=budget)
        _require(holmes_io._same_json(frozen, history) and holmes_io._same_json(saved, extra))
        _check(view, _expected(control, (*prior, *selected)), prior, selected, deferred, linked=True)

    # Compute both baselines from checked pages. Never dispatch an already issued request.
    def estimate(sides):
        initial = _outcome(_expected(control, prior))
        final = _outcome(_expected(control, (*prior, *sides)))
        return _stats(initial, final, prior, sides, [seeds[s] for s in sides], fixtures)

    before, after = _outcome(plan.summary), _outcome(view)
    stats = {
        "planned": _stats(before, after, prior, selected, fresh, fixtures),
        "fixed_estimate": estimate(_SIDES[:budget]),
        "deduplicated_estimate": estimate(dedup),
    }
    return stats, {"before": before, "after": after, "selected": list(selected)}


def experiment(api, folder, template):
    calls = Counter()
    totals = {str(b): {s: Counter() for s in _STRATEGIES} for b in range(3)}
    checks = []
    for control in controls._matrix():
        name, mode, _, _ = control
        fixtures = controls._fixtures(name, mode)

        def emit(side, history, *, name=name, fixtures=fixtures):
            pages = fixtures[_KINDS[side]]
            calls["dispatches"] += 1
            calls["page_reads"] += len(pages)
            return _dispatch(api, folder, template, name, side, pages, history)

        seeds = {s: emit(s, []) for s in _SIDES}
        calls["seed_calls"] += len(seeds)
        for label, prior in _PREFIX.items():
            for budget in range(3):
                stats, detail = _trial(control, prior, budget, seeds, emit, fixtures)
                for strategy, row in stats.items():
                    totals[str(budget)][strategy].update(row)
                checks.append({"service": name, "scenario": mode, "prefix": label, "budget": budget, **detail})
    _require(not api.counts.errors and not api.counts.backend_calls)
    _require(
        calls["dispatches"]
        == calls["seed_calls"] + sum(v["planned"]["additional_calls"] for v in totals.values())
    )
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": controls.upstream.SHA,
        "jq_version": controls.endpoint_controls._VERSION,
        "summary": {
            "configurations": calls["seed_calls"] // 2,
            "prefixes": len(_PREFIX),
            "model_calls": 0,
            **calls,
            "by_budget": totals,
        },
        "checks": checks,
    }


def reproduce(source, jq):
    template = controls.queries._templates(source)["jq"]
    api = controls.coach_dispatch._dispatcher(source)
    with controls.table._sandbox(jq, query_tools=True) as folder:
        return experiment(api, folder, template)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for flag in ("source", "jq", "out"):
        parser.add_argument("--" + flag, required=True, type=Path)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh output path")
    try:
        result = reproduce(args.source, args.jq)
        encoded = json.dumps(result, sort_keys=True, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(encoded)
    except Exception:  # noqa: BLE001 - do not print upstream errors or local paths
        parser.exit(2, "Could not verify synthetic Service decisions.\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
