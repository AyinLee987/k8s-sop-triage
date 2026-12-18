"""Is a request code visible on an earlier frontend completion ever copied into a tool call?

Count opportunities only. No claims about intention, traces, grades or fault.
Never write an actual identifier, argument, tool result or free text.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_comparison, redecision
from triage import (
    cart_request_review,
    decision_drift,
    dispatch_review,
    holmes_io,
    log_stages,
    log_target,
    query_review,
    tool_coach,
    turn_replay,
    visible_failures,
)
from triage.redecision import require

_SHAPE = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|[a-f0-9]{32}")


def _sources(history):
    arrivals = tool_coach._arrivals(history, latest_only=False)
    pages, facts, conflicts = cart_request_review._read_pages(arrivals, fill_log_default=True)
    by_issued = {pos["issued"]: req for pos, req, _ in arrivals}
    ids = defaultdict(list)
    for pos, page, _ in pages:
        params = query_review._object(by_issued[pos["issued"]]["function"]["arguments"])
        by_line = {
            row[visible_failures._DONE]: key for key, row in page.items() if visible_failures._DONE in row
        }
        for obs in visible_failures._observations(page, facts, conflicts):
            value = by_line[obs.completion_line]
            if len(value) >= 8:
                ids[value].append((pos, obs.completion_line, log_target.target(params)))
    return ids


def _contains(text, ids):
    return (any(v in text for v in ids), any(v[:8] in text for v in ids))


def _citation(pattern, params, sources):
    """Only a standalone exact or eight-character literal can bind a unique visible request."""
    hits = [key for key in sources if pattern in (key, key[:8])]
    if len(hits) != 1 or len(sources[hits[0]]) != 1:
        return None
    pos, line, pod = sources[hits[0]][0]
    if not pod or pod != log_target.target(params):
        return None
    return hits[0], {"issued": pos["issued"], "visible_from": pos["visible_from"], "line": line}


def _later(req, reply, identity):
    """A separate observation restricted to this query's own visible response."""
    params = query_review._object(req["function"]["arguments"])
    if parts := cart_request_review._page(req, reply, fill_log_default=True):
        checked, _, text, totals = parts
        lines = text.splitlines()
        require(len(lines) == totals["shown"])
        same = sum(
            holmes_io.parse_object(line.removeprefix(f"{checked['pod_name']}/server: ")).get("http.req.id")
            == identity
            for line in lines
        )
        return {"shown": len(lines), "same_request_lines": same}
    state, body = turn_replay.visible_body(params, reply, "fetch_pod_logs")
    if state == "verified" and (page := log_stages.parse_page(params, body)):
        return {"shown": 0, "matched": page["matched"], "outside": page["outside"], "stage": page["stage"]}
    return None


def audit(messages, archive=None):
    decision_drift._prefix(messages, False)
    turns, issued = dispatch_review._inventory(messages)
    require(not messages[-1].get("tool_calls"))
    counts = Counter()
    locations = []
    bound = {}
    for i, m in enumerate(messages):
        if m["role"] != "assistant" or not m.get("tool_calls"):
            continue
        counts["tool_turns"] += 1
        sources = _sources(messages[:i])
        ids = {key.lower() for key in sources}
        counts["turns_with_source"] += int(bool(ids))
        targets = log_target.previous(messages[: i + 1], issued)
        for call in m["tool_calls"]:
            fn = call["function"]
            text = fn["arguments"].lower()
            full, prefix = _contains(text, ids)
            shape = bool(_SHAPE.search(text))
            counts.update(
                calls=1,
                calls_with_source=int(bool(ids)),
                shape=int(shape),
                full=int(full),
                prefix=int(prefix),
            )
            note = {"turn": counts["tool_turns"], "issued": issued[call["id"]]}
            if full or prefix or shape:
                note.update(shape=shape, full=full, prefix=prefix)
            if fn["name"] == "fetch_pod_logs":
                counts["logs"] += 1
                params = query_review._object(fn["arguments"])
                if params is not None:
                    counts["decoded_logs"] += 1
                    counts["decoded_logs_with_source"] += int(bool(ids))
                    if target := targets.get(log_target.target(params)):
                        reason = target[1]
                        require(reason in ("pod_delete_event", "pod_name_gap"))
                        counts[reason] += 1
                        note["target"] = reason
                    for key in ("filter", "exclude_filter"):
                        if isinstance(value := params.get(key), str) and value:
                            counts[key] += 1
                            counts[key + "_with_source"] += int(bool(ids))
                            exact, partial = _contains(value.lower(), ids)
                            counts[key + "_full"] += int(exact)
                            counts[key + "_prefix"] += int(partial)
                            if partial:
                                note[key] = "full" if exact else "prefix"
                                if key == "filter" and (hit := _citation(value, params, sources)):
                                    identity, note["source"] = hit
                                    bound[note["issued"]] = (identity, note)
            if len(note) > 2:
                locations.append(note)
    require(counts["tool_turns"] + 1 == turns and counts["calls"] == len(issued))
    # Freeze candidate positions before attaching archive evidence or later replies.
    if bound and archive is not None:
        order, _ = dispatch_comparison._freeze(messages, static_checks=True)
        indices = {e["tool_call_id"]: i for i, e in enumerate(archive, 1)}
        require(len(indices) == len(order) == len(archive))
        cited = {note["source"]["issued"] for _, note in bound.values()}
        dispatch_comparison._check_originals(
            {"messages": messages, "tool_calls": archive, "result": messages[-1]["content"]},
            messages,
            indices,
            order,
            sorted(cited | set(bound)),
        )
    for pos, req, reply in tool_coach._arrivals(messages, latest_only=False):
        if pos["issued"] in bound:
            identity, note = bound[pos["issued"]]
            if arrival := _later(req, reply, identity):
                note["reply"] = {"visible_from": pos["visible_from"], **arrival}
    return counts, locations


def collect():
    total = Counter()
    entries = {}
    for name, h, archive in redecision.histories():
        summary, locations = audit(h, archive)
        total.update(summary)
        total["runs"] += 1
        for key in ("turns_with_source", "full", "prefix", "shape", "pod_delete_event", "pod_name_gap"):
            total["runs_" + key] += int(summary[key] > 0)
        if locations:
            entries[name] = locations
    return {"counts": dict(total), "locations": entries}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - do not expose private tool input in diagnostics
        raise SystemExit("Could not check the visibility of request identifiers.") from None
