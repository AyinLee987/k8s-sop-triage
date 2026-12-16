"""Test one hint-driven cart log retry on fixed synthetic inputs. No model or cluster access."""

from __future__ import annotations

import argparse
import json
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import cart_exclusion_repro as pages
from scripts import cart_exclusion_retry_repro as controls
from scripts import log_arguments_repro as upstream
from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from triage import (
    cart_exclusion_retry,
    cart_feedback,
    cart_retry_evidence,
    cart_rpc_review,
    holmes_io,
    turn_replay,
)

# First pages are intentionally identical. Outcomes include more rows with
# no usable pairing because the same request ID now has conflicting sessions.
_TAIL = {
    "quote": ("quote", 9),
    "convert": ("convert", 9),
    "probes": ("unpaired", 0),
    "word_in_description": ("unpaired", 0),
    "health_in_description": ("unpaired", 0),
    "conflict": (None, 9),
}
_STOP = {"read": "cart", "fits": "mixed", "displaces": "mixed"}


def _require(ok):
    if not ok:
        raise ValueError("cart dispatch control failed")


def _source(case):
    if case != "conflict":
        return controls._wire(case)
    rows = controls._wire("quote").splitlines()
    for i in range(9):
        position = pages._NOISE + 21 + 2 * i
        row = rows[position]
        _require('"message": "request error"' in row)
        rows[position] = row.replace('"session": "example-', '"session": "other-')
        _require(rows[position] != row)
    return "\n".join(rows)


def _step(api, history, cid, args):
    before = deepcopy(history)
    fn = {"name": cart_feedback.TOOL, "arguments": json.dumps(args)}
    request = SimpleNamespace(id=cid, function=SimpleNamespace(**fn))
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lambda **k: None)))
    returned = api.invoke(request, history, trace_span=span)
    client = deepcopy(returned.to_client_dict())
    # Reconstruct the unannotated control from this very call, including
    # its original clock and status. Never invoke the backend to compare it.
    tally = getattr(api, "cart_renders", None)
    call = api.result_type.model_validate(client) if tally is not None else returned
    original = deepcopy(call.to_llm_message())
    trial = cart_feedback.trial({"id": cid, "function": fn}, call, retry=True)
    _require(holmes_io._same_json(history, before))
    _require(holmes_io._same_json(call.to_llm_message(), original))
    _require(holmes_io._same_json(call.to_client_dict(), client))
    _require(cart_feedback.KEY not in json.dumps(client))
    if tally is not None:
        expected = trial[1] if trial else original
        reserved = {"reserved": True}
        _require(holmes_io._same_json(returned.to_llm_message(), expected))
        _require(holmes_io._same_json(returned.to_llm_message(supports_vision=False), expected))
        _require(holmes_io._same_json(returned.to_llm_message(reserved), call.to_llm_message(reserved)))
        _require(holmes_io._same_json(returned.to_client_dict(), client))
        tally["checked"] += 1
        tally["tagged"] += int(bool(trial))
        tally["refusals"] += int(cid == "repeat")
    if cid == "repeat":
        _require(
            not trial
            and call.result.status.value == "error"
            and call.result.error.startswith("Refusing to run this tool call")
        )
        return None
    _require(call.result.status.value == "success" and original["tool_call_id"] == cid)
    status, body = turn_replay.visible_body(args, original, cart_feedback.TOOL)
    _require(status == "verified" and body == client["result"]["data"])
    choice = cart_feedback.suggest(args, original, retry=True)
    _require(bool(choice) == bool(trial))
    if trial:
        _require(choice[0] == trial[0] and not cart_feedback.suggest(args, trial[1], retry=True))
    # Only pristine client results participate in the upstream duplicate check.
    history.append(client)
    return (trial[0] if trial else None), body


def _run(api, logs, case, *, evidence=False):
    original = {**pages._ARGS, "limit": controls._TRIALS.get(case, 60)}
    narrow = {**original, "exclude_filter": controls._NARROW}
    batch = retained._parse(logs, _source(case), pages._POD)
    fields = retained._fields(batch)
    calls, history = [], []
    attempts = 0

    def fetch(params):
        nonlocal attempts
        attempts += 1
        # The backend receives the validated PodLoggingTool argument object.
        args = params.model_dump()
        _require(len(calls) < 2 and holmes_io._same_json(args, narrow if calls else original))
        rows, body, _ = pages._render(logs, batch, args)
        _require(retained._fields(batch) == fields)
        calls.append((rows, body))
        return api.structured_type(status="success", params=args, data=body, return_code=0)

    tool = api.invoke.__self__.tool_executor.get_tool_by_name(cart_feedback.TOOL)
    with patch.object(tool._toolset, "fetch_pod_logs", fetch):
        first, body = _step(api, history, "first", original)
        _require(attempts == len(calls) == 1 and body == calls[0][1])
        if first != "ping":
            _require(case in _STOP and first == _STOP[case])
            return {"initial": first, "backend_calls": 1}, body
        # This scripted choice only sees the hint and the verified current page.
        # No case labels, outcomes or unseen records select the edit.
        candidate = cart_exclusion_retry._candidate(original, body)
        _require(holmes_io._same_json(candidate, narrow))
        final, updated = _step(api, history, "narrow", candidate)
        _require(len(calls) == 2 and updated == calls[1][1])
        _require(final != "ping" and cart_exclusion_retry._candidate(candidate, updated) is None)
        # A separate duplicate control must never reach the backend.
        _step(api, history, "repeat", candidate)
        _require(attempts == len(calls) == len(history) == 2)
    old, new = ({id(r) for r in rows} for rows, _ in calls)
    _require(old <= new and len(old) == len(calls[0][0]) == 30 and len(new) == len(calls[1][0]))
    _require([id(r) for r in calls[1][0] if id(r) in old] == [id(r) for r in calls[0][0]])
    expected, added = _TAIL[case]
    _require(final == expected and len(new) - len(old) == added)
    _require(new - old == {id(batch[pages._NOISE + 21 + 2 * i]) for i in range(added)})
    page = cart_rpc_review.reply(candidate, updated)
    if expected is None:
        _require(page is None)
    else:
        _require(page and len(page["groups"]) == 1)
        group = page["groups"][0]
        _require(group["count"] == 9 and group.get("rpc") == pages._NAMES.get(final))
        _require(group["state"] == ("unpaired" if final == "unpaired" else "caller"))
    detail = {}
    if evidence:
        measured = cart_retry_evidence.compare(original, body, candidate, updated)
        paired = 9 if final in ("quote", "convert") else 0
        conflicts = 9 if case == "conflict" else 0
        _require(
            measured
            == {
                "prior_unpaired": 9,
                "added_rows": added,
                "resolved": paired,
                "unresolved": 9 - paired - conflicts,
                "conflicts": conflicts,
                "by_rpc": {pages._NAMES[final]: paired} if paired else {},
            }
        )
        detail["evidence"] = measured
    return {
        **detail,
        "initial": first,
        "backend_calls": 2,
        "added_rows": added,
        "after": final,
        "paired": 9 if final in ("quote", "convert") else 0,
    }, body


def experiment(api, logs, *, evidence=False):
    rows, initial = {}, set()
    for case in (*_TAIL, *_STOP):
        rows[case], body = _run(api, logs, case, evidence=evidence)
        if case in _TAIL:
            initial.add(body)
    _require(len(initial) == 1)
    retried = [r for r in rows.values() if r["backend_calls"] == 2]
    detail = {}
    if evidence:
        detail["evidence"] = {
            key: sum(r["evidence"][key] for r in retried)
            for key in ("prior_unpaired", "added_rows", "resolved", "unresolved", "conflicts")
        }
    return {
        "version": 3 if evidence else 1,
        "sha": pinned.SHA,
        "synthetic": True,
        "summary": {
            **detail,
            "runs": len(rows),
            "retried": len(retried),
            "backend_calls": sum(r["backend_calls"] for r in rows.values()),
            "repeats_blocked": len(retried),
            "with_new_rows": sum(bool(r["added_rows"]) for r in retried),
            "with_new_pairs": sum(bool(r["paired"]) for r in retried),
            "new_pairs": sum(r["paired"] for r in retried),
        },
        "cases": rows,
    }


def compare(source, *, evidence=False):
    """Install only inside a fresh, isolated dispatcher with synthetic log input."""
    reference = experiment(upstream.load(source), pinned._load(source), evidence=evidence)
    api = upstream.load(source)
    cart_feedback.check_loaded(api.result_type, api.structured_type)
    dispatcher = api.invoke.__self__
    cart_feedback.install(type(dispatcher), api.result_type)
    api.invoke = dispatcher._invoke_llm_tool_call
    api.cart_renders = {"checked": 0, "tagged": 0, "refusals": 0}
    observed = experiment(api, pinned._load(source), evidence=evidence)
    _require(holmes_io._same_json(reference, observed))
    counts = api.cart_renders
    summary = observed["summary"]
    _require(counts["checked"] == summary["backend_calls"] + summary["repeats_blocked"])
    _require(counts["refusals"] == summary["repeats_blocked"])
    _require(counts["tagged"] == summary["backend_calls"] - 1)  # one session conflict
    return {
        **observed,
        "version": 4 if evidence else 2,
        "mode": cart_feedback.MODE,
        "summary": {**summary, "rendering": counts},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--adapter", action="store_true", help="compare an isolated opt-in message adapter")
    parser.add_argument(
        "--evidence", action="store_true", help="verify retry outcomes from the two visible pages"
    )
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose an unused filename")
    try:
        result = (
            compare(args.source, evidence=args.evidence)
            if args.adapter
            else experiment(upstream.load(args.source), pinned._load(args.source), evidence=args.evidence)
        )
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - do not emit a tool message or arguments
        parser.exit(2, "Cannot verify the synthetic retry comparison or write the report.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
