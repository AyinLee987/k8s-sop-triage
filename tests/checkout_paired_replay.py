"""Compare checkout marker extraction policies over tools, never over diagnosis labels."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_dispatch_coverage as audit

from scripts import checkout_markers as cli
from triage import (
    checkout_markers,
    holmes_io,
    log_claim_evidence,
    log_pages,
    trajectory,
)
from triage.log_preview import split_output


def _require(condition):
    if not condition:
        raise ValueError("inconsistent checkout replay")


def _trace(messages, calls):
    # Strip non-tool content from both cohorts. Retain a fixed empty terminal
    # report solely to exercise the same local observation and review path.
    history = [
        row
        if row["role"] == "tool"
        else {k: v for k, v in row.items() if k in ("role", "tool_calls")}
        for row in messages
    ]
    _require(history[-1]["role"] == "assistant" and not history[-1].get("tool_calls"))
    history[-1]["content"] = '{"root_causes":[]}'
    raw = {"messages": history, "tool_calls": calls, "result": history[-1]["content"]}
    requests, replies = holmes_io.completed_tools(history)
    prior = []
    for event, args, counts in log_claim_evidence._pages(
        raw, trajectory.review(raw), {"checkoutservice"}, requests, replies
    ):
        text = calls[event["call"] - 1]["result"]["data"]
        body, footer = split_output(text.replace("\r\n", "\n").lstrip("\n"))
        if footer and (
            page := checkout_markers.measure(event, args, counts, body, footer)
        ):
            prior.append(page)
    view = checkout_markers.inspect(raw)
    _require(view["state"] == "ready" and view["rpc_linked"] is False)
    pages = view["pages"]
    _require([x for x in pages if x in prior] == prior)
    new = []
    for page in pages:
        if page in prior:
            continue
        call = calls[page["call"] - 1]
        args = call["result"]["params"]
        _require(log_pages._paired_relative(args))
        cli.describe(page, None)
        new.append(
            {k: v for k, v in page.items() if k != "gaps"}
            | {"adjacent": len(page["gaps"])}
        )
    return {
        "prior_pages": len(prior),
        "prior_adjacent": sum(len(p["gaps"]) for p in prior),
        "added": new,
    }


def run():
    groups = {
        "pilots": (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        "learning_and_incident": audit.archive._records(),
    }
    rows = [
        {"source": name, "trace": n, **_trace(messages, calls)}
        for name, records in groups.items()
        for n, (messages, calls) in enumerate(records, 1)
    ]
    _require(len(rows) == 63)
    return {
        "version": 1,
        "tool_only": True,
        "rpc_linked": False,
        "traces": len(rows),
        "prior_pages": sum(r["prior_pages"] for r in rows),
        "prior_adjacent": sum(r["prior_adjacent"] for r in rows),
        "added": [
            {"source": r["source"], "trace": r["trace"], **p}
            for r in rows
            for p in r["added"]
        ],
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except (OSError, *audit.pilots._INVALID):
        sys.exit("Could not verify the checkout observations.")
