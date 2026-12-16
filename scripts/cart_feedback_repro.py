"""Measure possible Holmes message annotations without dispatching a historical request."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_arguments_repro as upstream
from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from scripts import trajectory_cost
from triage import cart_feedback as feedback
from triage import holmes_io, query_review, tool_evidence, trajectory, turn_replay

_POD = "frontend-synthetic"
_PREFIX = {
    "quote": "failed to get shipping quote: ",
    "cart": "could not retrieve cart: ",
    "convert": "failed to get shipping quote: failed to convert currency for shipping cost: ",
}
_CASES = {
    "quote": "quote",
    "cart": "cart",
    "convert": "convert",
    "mixed": "mixed",
    "unknown": "unknown",
    "different_request": "unpaired",
    "different_session": None,
    "ok": None,
}


def _require(ok):
    if not ok:
        raise ValueError("unexpected offline comparison")


def _wire(case):
    """Synthetic bodies only. The tightest display limit shows just the last completion."""
    rows = []
    for i, site in enumerate(("cart", "quote") if case == "mixed" else (case,)):
        event = {
            "http.req.id": f"request-{i}",
            "http.req.method": "GET",
            "http.req.path": "/cart",
            "session": f"synthetic-{i}",
        }
        start = 200 + 10 * i
        if case != "ok":
            label = _PREFIX.get(site, "unknown wrapper: ")
            reason = label + "rpc error: code = Unimplemented desc = synthetic detail"
            rows.append((start, {**event, "message": "request error", "severity": "error", "error": reason}))
        if case == "different_request":
            event["http.req.id"] = "other"
        if case == "different_session":
            event["session"] = "other"
        rows.append(
            (
                start + 1,
                {
                    **event,
                    "message": "request complete",
                    "http.resp.status": 200 if case == "ok" else 500,
                    "http.resp.took_ms": 4,
                },
            )
        )
    return "\n".join(
        f"[{_POD}/server] {pinned._at(ms)} " + json.dumps({**row, "timestamp": pinned._at(ms)})
        for ms, row in rows
    )


def _check_page(api, page, expected, *, retry=False):
    params, status, body = page
    _require(status == "success")
    history, invocations = [], []

    def invoke(given, context):
        _require(holmes_io._same_json(given, params) and context.tool_name == feedback.TOOL)
        invocations.append(context.tool_call_id)
        return api.structured_type(status=status, params=given, data=body, return_code=0)

    fake = SimpleNamespace(invoke=invoke, get_parameterized_one_liner=lambda _: "")
    dispatcher = api.invoke.__self__
    dispatcher.tool_executor.get_tool_by_name = lambda *a, **k: fake
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lambda **k: None)))
    fn = {"name": feedback.TOOL, "arguments": json.dumps(params)}
    for cid in ("original", "duplicate"):
        request = SimpleNamespace(id=cid, function=SimpleNamespace(**fn))
        call = api.invoke(request, history, trace_span=span)
        before, client = call.to_llm_message(), call.to_client_dict()
        trial = feedback.trial({"id": cid, "function": fn}, call, retry=retry)
        _require(client == call.to_client_dict() and before == call.to_llm_message())
        _require(feedback.KEY not in json.dumps(client))
        if cid == "original":
            _require(call.result.status.value == "success" and (trial[0] if trial else None) == expected)
            if trial:
                wanted = feedback.suggest(params, before, retry=retry)
                _require(wanted and trial[1] == call.to_llm_message(extra_metadata={feedback.KEY: wanted[1]}))
                _require(feedback.suggest(params, trial[1], retry=retry) is None)
            history.append(client)
        else:
            _require(
                not trial
                and call.result.status.value == "error"
                and call.result.error.startswith("Refusing to run this tool call")
            )
    _require(invocations == ["original"])


def checks(api, logs):
    records = []
    for case, expanded in _CASES.items():
        capture = retained.capture(
            logs,
            _wire(case),
            pod=_POD,
            start_time=pinned._at(0),
            end_time=pinned._at(1000),
            limit=1,
            expanded_limit=4,
            now=pinned.BASE + timedelta(seconds=2),
        )
        first = None if case == "ok" else "unpaired"
        _check_page(api, capture["first"], first)
        _check_page(api, capture["expanded"], expanded)
        records.append({"case": case, "limit_1": first, "limit_4": expanded})
    return {"pairs": records, "synthetic_invocations": len(records) * 2, "repeats_blocked": len(records) * 2}


def _retry_checks(api, logs):
    """Send only synthetic, filtered pages through the pinned message boundary."""
    from scripts import cart_exclusion_retry_repro as controls

    records = []
    for case, limit in controls._TRIALS.items():
        args = {**controls.original._ARGS, "limit": limit}
        batch = retained._parse(logs, controls._wire(case), controls.original._POD)
        _, body, _ = controls.original._render(logs, batch, args)
        # A mixture of known and missing pairs has a stronger warning, even
        # when there would be room for a query edit on this fixed batch.
        previous = {"read": "cart", "fits": "mixed", "displaces": "mixed"}.get(case, "unpaired")
        proposed = "ping" if previous == "unpaired" else previous
        for retry, expected in ((False, previous), (True, proposed)):
            _check_page(api, (args, "success", body), expected, retry=retry)
        records.append({"case": case, "before": previous, "after": proposed})
    return {"pairs": records, "synthetic_invocations": len(records) * 2, "repeats_blocked": len(records) * 2}


def audit(raw, result_type, *, retry=False):
    """Re-render immutable messages in isolation. Never send a stored request to a tool."""
    trajectory_cost.audit(raw)
    trace = trajectory.review(raw)
    history = holmes_io.history(raw)
    _require(history and not any(k in raw for k in ("cart_feedback_mode", "endpoint_feedback_mode")))
    replay = turn_replay.project(raw, trace)
    _require(replay.get("available"))
    requests, replies = {}, {}
    for message in history:
        if message["role"] == "assistant":
            for req in message.get("tool_calls") or []:
                requests[req["id"]] = req
        elif message["role"] == "tool":
            replies[message["tool_call_id"]] = message
            _require(not tool_evidence.metadata_field(message["content"], feedback.KEY))
    _require(len(replies) == len(requests) == len(raw["tool_calls"]))
    rows = []
    for event, saved in zip(replay["events"], raw["tool_calls"], strict=True):
        cid = saved["tool_call_id"]
        request, original = requests[cid], replies[cid]
        call = result_type.model_validate(saved)
        before, client = call.to_llm_message(), call.to_client_dict()
        _require(all(holmes_io._same_json(original.get(k), v) for k, v in before.items()))
        alternative = feedback.trial(request, call, retry=retry)
        _require(holmes_io._same_json(call.to_llm_message(), before))
        _require(holmes_io._same_json(call.to_client_dict(), client))
        _require(bool(alternative) == ("cart_reply" in event))
        if not alternative:
            continue
        params = query_review._object(request["function"]["arguments"])
        _require(not tool_evidence.result_problem(saved, params, message=original))
        choice = feedback.suggest(params, original, retry=retry)
        kind, tagged = alternative
        _require(choice and choice[0] == kind and saved["result"]["status"] == "success")
        _require(saved["result"]["data"] == client["result"]["data"])
        _require(tagged == call.to_llm_message(extra_metadata={feedback.KEY: choice[1]}, supports_vision=False))
        _require(feedback.suggest(params, tagged, retry=retry) is None)
        if retry:
            preview = event.get("cart_retry", {}).get("action") == "preview"
            unpaired = all(g["state"] == "unpaired" for g in event["cart_reply"]["groups"])
            _require((kind == "ping") == (preview and unpaired))
        added = len(tagged["content"].encode("utf8")) - len(before["content"].encode("utf8"))
        _require(added > 0)
        rows.append(
            {
                "call": event["call"],
                "kind": kind,
                "visible_from": event["visible_from"],
                "added_bytes": added,
                "appearances": trace["turns"] - event["visible_from"] + 1,
            }
        )
    return {"messages": len(replies), "rows": rows}


def _summary(rows, messages):
    return {
        "hints": len(rows),
        "unchanged": messages - len(rows),
        "runs_with_hint": len({r["run"] for r in rows}),
        "by_kind": dict(sorted(Counter(r["kind"] for r in rows).items())),
        "added_bytes": sum(r["added_bytes"] for r in rows),
        "carried_bytes": sum(r["added_bytes"] * r["appearances"] for r in rows),
    }


def _compare(before, after):
    """The replacement must not change the set of annotated messages or decision turns."""
    _require(len(before) == len(after))
    changes = []
    for old, new in zip(before, after, strict=True):
        if old == new:
            continue
        _require(old["kind"] == "unpaired" and new["kind"] == "ping")
        _require(new == {**old, "kind": "ping", "added_bytes": new["added_bytes"]})
        delta = new["added_bytes"] - old["added_bytes"]
        changes.append({**new, "extra_bytes": delta, "extra_carried_bytes": delta * new["appearances"]})
    return changes


def reproduce(source, *, retry=False):
    api = upstream.load(source)
    logs = pinned._load(source)
    synthetic = checks(api, logs)
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    rows, revised = [], []
    messages = 0
    for path in paths:
        raw = holmes_io.read_response(path)
        detail = audit(raw, api.result_type)
        if retry:
            alternative = audit(raw, api.result_type, retry=True)
            _require(alternative["messages"] == detail["messages"])
            revised.extend({"run": path.stem, **item} for item in alternative["rows"])
        messages += detail["messages"]
        rows.extend({"run": path.stem, **item} for item in detail["rows"])
    callers = [r for r in rows if r["kind"] in feedback.CALLERS]
    report = {
        "version": 2 if retry else 1,
        "sha": upstream.SHA,
        "synthetic": synthetic,
        "summary": {
            "runs": len(paths),
            "messages": messages,
            "caller_only": _summary(callers, messages),
            "all_checks": _summary(rows, messages),
        },
        "hints": rows,
    }
    if retry:
        changes = _compare(rows, revised)
        report["retry_checks"] = _retry_checks(api, logs)
        report["replacements"] = changes
        report["summary"]["with_retry"] = _summary(revised, messages)
        report["summary"]["delta"] = {
            "replaced": len(changes),
            "extra_bytes": sum(r["extra_bytes"] for r in changes),
            "extra_carried_bytes": sum(r["extra_carried_bytes"] for r in changes),
        }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--retry", action="store_true", help="also compare one conditional hint replacement")
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            parser.error("use a new file")
        result = reproduce(args.source, retry=args.retry)
        with args.out.open("x", encoding="utf-8", newline="\n") as dest:
            dest.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - never print validation details containing archived messages
        parser.exit(2, "Cannot verify pinned source, synthetic controls, original messages or output.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
