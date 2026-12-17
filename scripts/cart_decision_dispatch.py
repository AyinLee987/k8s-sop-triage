"""Compare one additional cart-log dispatch per strategy on six fixed synthetic sources.

The planner sees the original untagged first response only. Check each
proof against the actual source positions. No Service, model or cluster.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_exclusion_repro as pages
from scripts import cart_replan_capture as capture
from scripts import coach_dispatch
from scripts import log_arguments_repro as upstream
from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from triage import (
    cart_decision,
    cart_feedback,
    cart_request_review,
    holmes_io,
    log_funnel,
    query_arguments,
    tool_evidence,
    turn_replay,
)
from triage.log_preview import split_output

_ARMS = ("decision", "narrow", "open")
_STATES = ("recovered", "pending", "unresolved", "conflict")


def _require(ok):
    if not ok:
        raise ValueError("inconsistent cart decision dispatch")


def _positions(batch, arm):
    """Independent source layout. A probe has no request ID."""
    first = pages._NOISE + 21
    _require(len(batch) == first + 18)
    positions = [] if arm == "decision" else list(range(pages._NOISE, first))
    for i in range(first, len(batch), 2):
        row = holmes_io.parse_object(batch[i].content)
        if arm == "open" or (
            row["message"] == "request error"
            and (
                arm == "decision"
                or (arm == "narrow" and "ping failed" not in row["error"] and "unhealthy" not in row["error"])
            )
        ):
            positions.append(i)
        positions.append(i + 1)
    return positions


def _render(logs, batch, args, arm):
    """Use identical parsed objects and a fixed clock for all filters."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (pinned.BASE + timedelta(seconds=17)).astimezone(tz)

    params = logs.FetchPodLogsParams(**args)
    _require(holmes_io._same_json(params.model_dump(), args))
    shown, count, fallback, other, removed, excluded = logs.filter_logs(list(batch), params)
    wanted = _positions(batch, arm)
    matched = len(wanted) if arm == "decision" else 39
    _require(not fallback and not other and removed == len(batch) - matched)
    _require(count == len(shown) == len(wanted) <= args["limit"] and excluded == matched - count)
    _require(all(row is batch[i] for row, i in zip(shown, wanted, strict=True)))
    body = logs.format_logs(logs=shown, display_container_name=False)
    with patch.dict(logs.add_metadata.__globals__, datetime=Clock):
        footer = logs.add_metadata(
            params=params,
            total_count=len(batch),
            filtered_logs=shown,
            filtered_count_before_limit=count,
            used_substring_fallback=fallback,
            exclude_used_substring_fallback=other,
            removed_by_include_filter=removed,
            removed_by_exclude_filter=excluded,
            has_multiple_containers=False,
        )
    text = "\n".join([body, *footer])
    _require(split_output(text)[0].splitlines() == [batch[i].content for i in wanted])
    _require(
        log_funnel.filtering(args, text)
        == {
            "total": len(batch),
            "matched": matched,
            "excluded": excluded,
            "available": count,
            "shown": count,
        }
    )
    return text, wanted


def _dispatch(api, logs, batch, arm, args, history):
    # Identical call IDs across independent continuations keep byte counts comparable.
    cid = "entry" if arm == "entry" else "followup"
    before, fields = deepcopy(history), retained._fields(batch)
    results = []

    def fetch(params):
        _require(holmes_io._same_json(params.model_dump(), args))
        body, positions = _render(logs, batch, args, arm)
        results.append((body, positions))
        return api.structured_type(status="success", params=args, data=body, return_code=0)

    tool = api.invoke.__self__.tool_executor.get_tool_by_name(cart_feedback.TOOL)
    req = {"id": cid, "function": {"name": cart_feedback.TOOL, "arguments": json.dumps(args)}}
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))
    with patch.object(tool._toolset, "fetch_pod_logs", fetch):
        call = api.invoke(coach_dispatch._worker(req), history, trace_span=span)
    receipt, reply = deepcopy(call.to_client_dict()), deepcopy(call.to_llm_message())
    _require(holmes_io._same_json(before, history) and retained._fields(batch) == fields)
    _require(len(results) == 1 and query_arguments.receipt_consistent(receipt, req, reply))
    _require(
        receipt["result"]["status"] == "success"
        and not tool_evidence.result_problem(receipt, args, message=reply)
    )
    status, body = turn_replay.visible_body(args, reply, cart_feedback.TOOL)
    _require(status == "verified" and body == receipt["result"]["data"] == results[0][0])
    _require(holmes_io._same_json(receipt["result"]["params"], args))
    return [{"role": "assistant", "tool_calls": [req]}, reply], receipt, results[0][1]


def _freeze(history):
    before = deepcopy(history)
    plan = cart_decision.preview(history, budget=1)
    _require(holmes_io._same_json(before, history) and plan and len(plan.queries) == 1)
    draft = plan.queries[0]
    _require(draft.issued == 1 and draft.completion_lines == tuple(range(22, 31)))
    _require(
        holmes_io._same_json(
            draft.params,
            {
                **pages._ARGS,
                "filter": draft.params["filter"],
                "exclude_filter": None,
            },
        )
    )
    return {
        "decision": deepcopy(draft.params),
        **{key: {**pages._ARGS, **capture._LOGS[key]} for key in ("narrow", "open")},
    }


def _reference(batch, initial, shown):
    """No case label or hidden record can supply an observed error."""
    expected = {key: [] for key in _STATES}
    for line, pos in enumerate(initial[21:], 22):
        location = {"issued": 1, "line": line}
        done = holmes_io.parse_object(batch[pos].content)
        _require(pos in shown and done["message"] == "request complete" and done["http.resp.status"] == 500)
        prior = holmes_io.parse_object(batch[pos - 1].content) if pos - 1 in shown else None
        if not prior or prior["message"] == "probe":
            expected["unresolved"].append(location)
        elif prior["session"] != done["session"]:
            expected["conflict"].append(location)
        else:
            _require(prior["message"] == "request error" and prior["http.req.id"] == done["http.req.id"])
            (rpc,) = (
                pages._NAMES[k]
                for k in ("quote", "convert")
                if prior["error"].startswith(pages._ERRORS[k] + "rpc error: code = Unavailable desc = ")
            )
            expected["recovered"].append(
                {
                    **location,
                    "later": {
                        "issued": 2,
                        "turn": 2,
                        "visible_from": 3,
                        "completion_line": shown.index(pos) + 1,
                        "error_line": shown.index(pos - 1) + 1,
                        "rpc": rpc,
                        "code": "Unavailable",
                    },
                }
            )
    return expected


def _score(batch, initial, history, arm, shown, extra):
    expected = _reference(batch, initial, shown)
    view = cart_request_review.review([*history, *extra])
    _require(view and view["verified_frontend_pages"] == 2 and not view["omitted_pages"])
    # Every completion is retained on these fixed sources. A missing
    # reference is accepted only for an independently observed conflict.
    observed = {key: [] for key in _STATES}
    remaining = set(range(22, 31))
    for item in view["requests"]:
        first, later = item["references"]
        line = first["completion_line"]
        _require(line in remaining and first["issued"] == 1 and later["issued"] == 2)
        _require(initial[line - 1] == shown[later["completion_line"] - 1])
        remaining.remove(line)
        old = {"issued": 1, "line": line}
        if "rpc" in later:
            observed["recovered"].append({**old, "later": later})
        else:
            observed["unresolved"].append(old)
    observed["conflict"] = [{"issued": 1, "line": i} for i in sorted(remaining)]
    _require(holmes_io._same_json(expected, observed))
    if arm == "decision":
        _require(holmes_io._same_json(expected, cart_decision.link(history, extra, budget=1)))
    args = extra[0]["tool_calls"][0]["function"]["arguments"]
    query_bytes, reply_bytes = len(args.encode("utf8")), len(extra[1]["content"].encode("utf8"))
    return {
        **{k: len(v) for k, v in observed.items()},
        "rows": len(shown),
        "arguments_bytes": query_bytes,
        "reply_bytes": reply_bytes,
        "extra_bytes": query_bytes + reply_bytes,
    }


def experiment(api, logs):
    first = fixed = None
    cases = {}
    totals = {name: Counter() for name in _ARMS}
    for case in capture._SOURCES:
        batch = retained._parse(logs, capture._wire(case), pages._POD)
        history, receipt, initial = _dispatch(api, logs, batch, "entry", dict(pages._ARGS), [])
        choices = _freeze(history)
        if first is None:
            first, fixed = deepcopy(history), deepcopy(choices)
        _require(holmes_io._same_json(history, first) and holmes_io._same_json(choices, fixed))
        cases[case] = {}
        for arm in _ARMS:
            extra, _, shown = _dispatch(api, logs, batch, arm, choices[arm], [deepcopy(receipt)])
            result = _score(batch, initial, history, arm, shown, extra)
            cases[case][arm] = result
            totals[arm].update(result)
            totals[arm]["complete"] += int(result["recovered"] == 9)
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": upstream.SHA,
        "summary": {
            "same_initial_response": len(cases),
            "dispatches": len(cases) * (1 + len(_ARMS)),
            "limit": pages._ARGS["limit"],
            "model_calls": 0,
            "strategies": {k: dict(v) for k, v in totals.items()},
        },
        "cases": cases,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "logs-source", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh output path")
    try:
        result = experiment(coach_dispatch._dispatcher(args.source), pinned._load(args.logs_source))
        payload = json.dumps(result, sort_keys=True, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(payload + "\n")
    except Exception:  # noqa: BLE001 - keep tool output and local source paths private
        parser.exit(2, "Could not verify synthetic cart decision dispatch.\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
