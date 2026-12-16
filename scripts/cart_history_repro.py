"""Recompute optional cart feedback over untouched learning messages. No dispatch or model."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from scripts import log_arguments_repro as upstream
from scripts import trajectory_cost
from triage import cart_experiment as experiment
from triage import cart_feedback as feedback
from triage import holmes_io, tool_evidence


def _require(ok):
    if not ok:
        raise ValueError("unverifiable cart history")


def _replace(raw, history):
    return {**raw, **{key: history for key in ("messages", "conversation_history") if key in raw}}


def _controls(data, position, before, tagged, hint):
    """All damage is local to a new list and a single new tool message."""
    history = holmes_io.history(data)
    key = json.dumps(feedback.KEY)
    wrong = feedback._HINTS["quote" if hint != feedback._HINTS["quote"] else "unpaired"]
    changes = {
        "omitted": before["content"],
        "substituted": tagged["content"].replace(hint, wrong, 1),
        "duplicate": tagged["content"].replace(key, key + ':"invalid",' + key, 1),
        "extra": tagged["content"].replace(key, '"extra":1,' + key, 1),
    }
    for label, content in changes.items():
        _require(content != tagged["content"])
        damaged = list(history)
        damaged[position] = {**tagged, "content": content}
        _require(experiment.check(_replace(data, damaged), feedback.MODE) == ("invalid_cart_feedback", None))
        yield label


def audit(raw, result_type):
    trajectory_cost.audit(raw)
    history = holmes_io.history(raw)
    _require(history and not experiment.marked(raw))
    requests = {r["id"]: r for m in history if m.get("role") == "assistant" for r in m.get("tool_calls") or []}
    calls = {c["tool_call_id"]: c for c in raw["tool_calls"]}
    # The stub returns a reconstructed result. It has no executor and never sees a live API.
    adapt = feedback.adapt(lambda call, request: call, result_type)
    updated = list(history)
    tagged = []
    messages = 0
    for i, m in enumerate(history):
        if m["role"] != "tool":
            continue
        messages += 1
        cid = m["tool_call_id"]
        request = requests[cid]
        call = result_type.model_validate(calls[cid])
        original, client = call.to_llm_message(), call.to_client_dict()
        _require(all(holmes_io._same_json(m.get(k), v) for k, v in original.items()))
        obj = adapt(call, SimpleNamespace(id=cid, function=SimpleNamespace(**request["function"])))
        rendered = obj.to_llm_message()
        trial = feedback.trial(request, call, retry=True)
        _require(holmes_io._same_json(rendered, trial[1] if trial else original))
        _require(holmes_io._same_json(call.to_llm_message(), original))
        _require(holmes_io._same_json(obj.to_client_dict(), client))
        if not trial:
            continue
        hint = feedback._HINTS[trial[0]]
        _require(tool_evidence.only_hint(original, rendered, feedback.KEY, hint))
        updated[i] = {**m, "content": rendered["content"]}
        clean, changed = experiment.visible(request, updated[i])
        _require(changed and holmes_io._same_json(m, clean))
        tagged.append((i, hint))
    data = _replace({**raw, experiment.MODE: feedback.MODE}, updated)
    _require(experiment.check(data, feedback.MODE) == (None, len(tagged)))
    _require(experiment.check(data, None) == ("unexpected_cart_feedback_mode", None))
    rejected = Counter()
    for i, hint in tagged:
        rejected.update(_controls(data, i, history[i], updated[i], hint))
    return data, {
        "messages": messages,
        "hints": len(tagged),
        "restored": len(tagged),
        "rejected": dict(sorted(rejected.items())),
    }


def compare(raw, annotated):
    """Check that validating an opt-in hint does not change the evidence or historical usage."""
    from scripts import turn_replay_repro
    from triage import (
        cart_exclusion_review,
        log_window,
        review_notes,
        trajectory,
        turn_replay,
    )

    _require(holmes_io._same_json(holmes_io.history(raw), holmes_io.evidence_history(annotated)))
    _require(trajectory_cost.audit(annotated) == trajectory_cost.audit(raw))
    before = trajectory.review(raw)
    trace = trajectory.review(annotated)
    _require(holmes_io._same_json(trace, before))
    _require(holmes_io._same_json(turn_replay.project(raw, before), turn_replay.project(annotated, trace)))
    _require(log_window.audit(raw) == log_window.audit(annotated))
    _require(review_notes.collect(raw, before) == review_notes.collect(annotated, trace))
    _require(cart_exclusion_review.inspect(raw, before) == cart_exclusion_review.inspect(annotated, trace))
    return turn_replay_repro.check(annotated)


def reproduce(source, *, replay=False):
    result_type = upstream.load(source).result_type
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    checks, failures, prefixes = [], Counter(), Counter()
    for path in paths:
        raw = holmes_io.read_response(path)
        annotated, stats = audit(raw, result_type)
        if replay:
            prefixes.update(compare(raw, annotated))
        failures.update(stats.pop("rejected"))
        checks.append({"run": path.stem, **stats})
    report = {
        "version": 2 if replay else 1,
        "sha": upstream.SHA,
        "mode": feedback.MODE,
        "summary": {
            "runs": len(checks),
            "without_hint": sum(r["hints"] == 0 for r in checks),
            **{key: sum(r[key] for r in checks) for key in ("messages", "hints", "restored")},
            "rejected": dict(sorted(failures.items())),
        },
        "checks": checks,
    }
    if replay:
        report["summary"]["prefixes"] = dict(sorted(prefixes.items()))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--replay", action="store_true", help="compare every decision and local finding")
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose an unused filename")
    try:
        result = reproduce(args.source, replay=args.replay)
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - never print inputs or serializer failures
        parser.exit(2, "Cannot verify feedback histories or write the comparison.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
