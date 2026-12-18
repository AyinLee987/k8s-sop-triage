"""Contrast opposite public claims on identical, frozen tool decisions.

The observation is frozen before the archived copy is used to count exact
status values. Artificial statements are probes, never model judgements.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_comparison, redecision
from triage import (
    cart_request_review,
    decision_assertion,
    decision_drift,
    dispatch_review,
    holmes_io,
    log_preview,
    tool_coach,
)
from triage.redecision import require


def _reference(data, pod, *, witness=None):
    """Scan the archived lines independently of the runtime request matcher."""
    text, footer = log_preview.split_output(data.replace("\r\n", "\n").lstrip("\n"))
    require(footer)
    lines = text.splitlines()
    completions = 0
    first = None
    for i, line in enumerate(lines, 1):
        row = json.loads(line.removeprefix(f"{pod}/server: "))
        if row["message"] != "request complete":
            continue
        completions += 1
        status = row["http.resp.status"]
        require(type(status) is int)
        if i == witness:
            require(status == 500)
        if status == 500 and first is None:
            first = i
    require(completions > 0)
    if witness is not None:
        require(type(witness) is int and 1 <= witness <= len(lines) and first is not None)
        require(
            json.loads(lines[witness - 1].removeprefix(f"{pod}/server: "))["message"] == "request complete"
        )
        return {"shown": len(lines), "completions": completions, "witness_500_line": witness}
    return {"shown": len(lines), "completions": completions, "first_500_line": first}


def _probe(prefix, pos, ref, reply_id, *, allow_witness=False):
    """Mutate copies of the current public text only. Never turn them into later history."""
    msg = prefix[-1]
    turn, issued = dispatch_review._inventory(prefix)
    require(msg["tool_calls"] and turn == pos["visible_from"])
    n = pos["issued"]
    require(issued[reply_id] == n)
    original = decision_drift.pending(prefix, compacted=False)
    require(original is not None)
    unverified = {"turn": turn, "state": "unverifiable"}

    def draft(mode, number):
        return {**msg, "content": f"[[shown:{mode}:http_500:issued={number}]]"}

    results = []
    for mode in ("some", "none"):
        current = draft(mode, n)
        changed = [*prefix[:-1], current]
        answer = decision_assertion.check(changed, compacted=False, allow_witness=allow_witness)
        present = "witness_500_line" in ref or ref["first_500_line"] is not None
        state = "supported" if (mode == "some") == present else "refuted"
        require(
            holmes_io._same_json(
                answer,
                {
                    **ref,
                    "turn": turn,
                    "claim": mode,
                    "state": state,
                    "sent": pos["turn"],
                    "issued": n,
                    "visible_from": turn,
                },
            )
        )
        require(holmes_io._same_json(decision_drift.pending(changed, compacted=False), original))
        hidden = [
            {**m, "content": "[withheld]"} if m["role"] == "tool" and m["tool_call_id"] == reply_id else m
            for m in changed
        ]
        require(decision_assertion.check(hidden, compacted=False, allow_witness=allow_witness) == unverified)
        future = issued[msg["tool_calls"][0]["id"]]
        require(future > n)
        require(
            decision_assertion.check(
                [*prefix[:-1], draft(mode, future)], compacted=False, allow_witness=allow_witness
            )
            == unverified
        )
        results.append(state)
    return results


def audit(history, archive, *, allow_witness=False):
    order, _ = dispatch_comparison._freeze(history, static_checks=True)
    indices = {c["tool_call_id"]: i for i, c in enumerate(archive, 1)}
    require(len(indices) == len(order) == len(archive))
    totals = Counter()
    pages = []
    for i, msg in enumerate(history):
        if msg["role"] != "assistant":
            continue
        prefix = history[: i + 1]
        tools = bool(msg.get("tool_calls"))
        if tools:
            baseline = decision_assertion.check(prefix, compacted=False, allow_witness=allow_witness)
            require(baseline is not None)
            totals["original_" + baseline["state"]] += 1
        batch = 0
        for pos, req, reply in tool_coach._arrivals(history[:i]):
            if req["function"]["name"] != "fetch_pod_logs":
                continue
            totals["log_replies"] += 1
            try:
                parts = cart_request_review._page(req, reply, fill_log_default=True)
            except cart_request_review._INVALID:
                continue
            if not parts:
                continue
            totals["frontend_pages"] += 1
            if not (proof := decision_assertion._page(req, reply, allow_witness=allow_witness)):
                continue
            totals["checkable_pages"] += 1
            params, _, _, counts = parts
            n = pos["issued"]
            cid = req["id"]
            require(cid == order[n - 1][0] == reply["tool_call_id"])
            dispatch_comparison._check_originals(
                {"messages": history, "tool_calls": archive, "result": history[-1]["content"]},
                history,
                indices,
                order,
                [n],
            )
            witness = proof.get("witness_500_line")
            ref = _reference(archive[indices[cid] - 1]["result"]["data"], params["pod_name"], witness=witness)
            ref["omitted"] = counts["available"] - ref["shown"]
            require(holmes_io._same_json(proof, ref))
            present = witness is not None or ref["first_500_line"] is not None
            totals["has_500" if present else "no_500"] += 1
            if not tools:
                totals["before_submission"] += 1
                continue
            batch += 1
            states = _probe(prefix, pos, ref, cid, allow_witness=allow_witness)
            totals.update(states)
            totals["withheld_unknown"] += len(states)
            totals["future_unknown"] += len(states)
            totals["probed_pages"] += 1
            totals["probed_500"] += int(present)
            totals["probed_omitted"] += int(ref["omitted"] > 0)
            pages.append({**pos, **ref})
        if batch:
            totals["tool_turns_with_page"] += 1
            totals["multi_page_turns"] += int(batch > 1)
            totals["nonempty_public_turns"] += int(bool((msg.get("content") or "").strip()))
    return totals, pages


def collect(*, allow_witness=False):
    counts = Counter()
    pages = {}
    for name, h, archive in redecision.histories():
        summary, records = audit(h, archive, allow_witness=allow_witness)
        counts.update(summary)
        counts["runs"] += 1
        if records:
            pages[name] = records
    counts["probed_runs"] = len(pages)
    return {"counts": dict(counts), "pages": pages, **({"allow_witness": True} if allow_witness else {})}


if __name__ == "__main__":
    try:
        cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
        cli.add_argument(
            "--allow-witness", action="store_true", help="A verified 500 suffices for presence only"
        )
        print(
            json.dumps(collect(allow_witness=cli.parse_args().allow_witness), allow_nan=False, sort_keys=True)
        )
    except Exception:  # noqa: BLE001 - never print any part of an archived input
        raise SystemExit("Could not validate a frozen status assertion.") from None
