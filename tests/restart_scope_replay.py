"""Audit only verified table projections and their visibility before a multi-container log page."""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import chain
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_handoff_replay as archive

from triage import (
    decision_columns,
    query_review,
    tool_coach,
    tool_evidence,
    turn_replay,
)
from triage.redecision import require
from triage.restart_coverage import _ALL, _FIRST, projection

__all__ = ["_ALL", "_FIRST", "prior", "projection", "run", "tables"]

_TOOL = "kubernetes_tabular_query"


def tables(messages, calls, stats):
    saved = {call["tool_call_id"]: call for call in calls}
    require(len(saved) == len(calls))
    result = []
    for pos, req, msg in tool_coach._arrivals(messages, latest_only=False):
        if req["function"]["name"] != _TOOL:
            continue
        params = decision_columns.table_args(req)
        if (
            not params
            or params["kind"].lower() not in ("pod", "pods")
            or params.get("namespace") != "boutique"
        ):
            continue
        call = saved[req["id"]]
        state, body = turn_replay.visible_body(params, msg, _TOOL)
        require(
            state == "verified" and call["tool_name"] == _TOOL and type(call["result"].get("data")) is str
        )
        require(not tool_evidence.problem(call, params, msg, body.strip(), compare_archive=True))
        data = query_review._object(body)
        category = query_review._classify("table", params, data)
        stats[category] += 1
        if category != "nonempty":
            continue
        table = projection(params, data)
        if table:
            result.append({**pos, **table})
    return result


def prior(tables, name, turn):
    """An earlier issued call in this same parallel draft is not an earlier observation."""
    known = [t for t in tables if name in t["rows"] and t["visible_from"] <= turn]
    if not known:
        return "unknown"
    return "wildcard_seen" if any(t["scope"] == "wildcard" for t in known) else "first_only"


def run():
    pilots = archive.audit.pilots
    records = chain((pilots._tools(raw) for _, raw in pilots._verified()), archive.audit.archive._records())
    summary, categories, queries, rows = Counter(), Counter(), Counter(), Counter()
    by_service = {"business": Counter(), "loadgenerator": Counter()}
    for messages, calls in records:
        pages = archive._trace(messages, calls)
        checked = tables(messages, calls, categories)
        summary.update(traces=1, log_calls=len(pages), with_table=bool(checked))
        for table in checked:
            scope = table["scope"]
            queries[scope] += 1
            queries["with_names"] += table["names"]
            queries["first_alongside_spec_first"] += scope == "first" and table["spec_first"]
            for counts in table["rows"].values():
                rows[scope] += 1
                rows["multiple_counters"] += len(counts) > 1
                rows["nonzero"] += any(counts)
        multi = False
        for page in pages:
            if "losses" not in page:
                continue
            summary["checked_pages"] += 1
            if not page["multiple_containers"]:
                continue
            multi = True
            params = calls[page["call"] - 1]["result"]["params"]
            require(params["namespace"] == "boutique")
            name = params["pod_name"]
            group = "loadgenerator" if page["service"] == "loadgenerator" else "business"
            by_service[group][prior(checked, name, page["turn"])] += 1
        summary["with_multi"] += multi
    require(summary["traces"] == 63 and summary["log_calls"] == 1387)
    return {
        "records": summary,
        "pod_tables": categories,
        "projections": queries,
        "rows": rows,
        "prior_to_multi": by_service,
    }


def decisions():
    """Compare only emitted positions and counts with independently archive-bound table rows."""
    from scripts import redecision
    from triage import restart_coverage

    stats = Counter()
    for _, messages, calls in redecision.histories():
        stats["cases"] += 1
        archive_rows = tables(messages, calls, Counter())
        frozen = []
        for i, step in enumerate(messages):
            if step["role"] == "assistant":
                for row in restart_coverage.at_decision(messages[:i]):
                    require(row["visible_from"] == sum(m["role"] == "assistant" for m in messages[: i + 1]))
                    frozen.append(row)
        require(len(frozen) == len(archive_rows))
        for actual, saved in zip(frozen, archive_rows, strict=True):
            require(all(actual[k] == saved[k] for k in ("issued", "turn", "visible_from", "scope")))
            values = [x for counts in saved["rows"].values() for x in counts]
            require(actual["rows"] == len(saved["rows"]) and actual["counters"] == len(values))
            require(actual["nonzero"] == sum(n > 0 for n in values))
            stats[actual["scope"]] += 1
            stats["rows"] += actual["rows"]
            stats["bytes"] += len(restart_coverage.describe(actual).encode("utf8"))
    return stats


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(allow_abbrev=False)
    cli.add_argument("--decisions", action="store_true")
    print(json.dumps(decisions() if cli.parse_args().decisions else run(), sort_keys=True))
