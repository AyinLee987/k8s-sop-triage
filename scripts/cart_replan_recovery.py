"""Compare two fixed single log follow-ups on the pinned synthetic cart capture.

Read only the entry and the chosen reply in each arm. The original capture
has no client archive or model decisions. Reconstruct successful client
receipts from the visible replies and generate any second header locally.
This checks evidence accounting, not adoption, causation or model accuracy.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import cart_replan_score as judge
from scripts import cart_replan_session as driver
from triage import (
    cart_exclusion_retry,
    cart_experiment,
    cart_feedback,
    cart_hint_followup,
    cart_hint_recovery,
    holmes_io,
    tool_evidence,
    turn_replay,
)

_ACTIONS = ("open", "narrow")
_STATES = ("recovered", "unresolved", "conflict", "unverified")


def _require(ok):
    if not ok:
        raise ValueError("inconsistent synthetic cart recovery")


def _exchange(page, action):
    request, raw = page["request"], page["reply"]
    fn = request["function"]
    _require(request["id"] == raw["tool_call_id"] == action and fn["name"] == cart_feedback.TOOL)
    params = holmes_io.parse_object(fn["arguments"])
    status, body = turn_replay.visible_body(params, raw, cart_feedback.TOOL)
    _require(status == "verified")
    tagged = raw
    if action == "entry":
        tagged = page["tagged"]
    elif choice := cart_feedback.suggest(params, raw, retry=True):
        echo, meta, text = tool_evidence._parts(raw["content"])
        header = json.dumps({cart_feedback.KEY: choice[1], **meta})
        tagged = {**raw, "content": echo + "\n" + tool_evidence._META + header + text}
    restored, changed = cart_experiment.visible(request, tagged)
    _require(holmes_io._same_json(restored, raw) and (action != "entry" or changed))
    result = {"status": "success", "data": body, "params": params, "return_code": 0}
    receipt = {"tool_call_id": action, "tool_name": fn["name"], "result": result}
    return [{"role": "assistant", "tool_calls": [request]}, tagged], receipt


def _archive(entry, followup, action):
    _require(action in _ACTIONS)
    initial, first = _exchange(entry, "entry")
    next_turn, second = _exchange(followup, action)
    before = first["result"]
    plan = cart_exclusion_retry.plan(before["params"], before["data"])
    _require(plan and plan["action"] == "preview")
    expected = {**before["params"], "exclude_filter": None}
    if action == "narrow":
        expected = cart_exclusion_retry._candidate(before["params"], before["data"])
    _require(holmes_io._same_json(expected, second["result"]["params"]))
    end = {"role": "assistant", "content": "Synthetic replay complete."}
    return {
        cart_experiment.MODE: cart_feedback.MODE,
        "prompt_version": "v4",
        "messages": [*initial, *next_turn, end],
        "tool_calls": [first, second],
        "result": end["content"],
    }, plan["unpaired"]


def _case(entry, followup, action):
    data, targets = _archive(entry, followup, action)
    source = cart_hint_followup.audit(data)[0]
    _require(source["call"] == 1 and source["kind"] == "ping")
    rows = cart_hint_recovery.audit(data)
    _require(len(rows) == targets and all(r["state"] in _STATES for r in rows))
    # Cross-check actual citations against the existing visible-page scorer.
    # It shares the frontend parser. There is no independent ground truth here.
    selected = {"entry": entry, action: followup}
    supported = list(judge._supported(selected, (action,)))
    citations = []
    for row in rows:
        if row["state"] != "recovered":
            continue
        ref = row["evidence"]
        _require(ref["call"] == 2 and ref["hint_call"] == 1 and ref["method"] == action)
        citations.append(
            {
                "page": action,
                "rpc": ref["rpc"],
                "code": ref["code"],
                "error": ref["error_line"],
                "completion": ref["completion_line"],
            }
        )
    _require(holmes_io._same_json(citations, supported))
    return source, Counter(r["state"] for r in rows), len(supported)


def _arm(tapes, action):
    _require(action in _ACTIONS)
    initial, replies = set(), set()
    matches, outcomes, states = Counter(), Counter(), Counter()
    for tape in tapes:
        entry, selected = tape["pages"]["entry"], tape["pages"][action]
        initial.add(entry["tagged"]["content"])
        replies.add(selected["reply"]["content"])
        old, counts, supported = _case(entry, selected, action)
        states.update(counts)
        outcomes["visible_pairs"] += supported
        outcomes["worlds_with_recovery"] += int(bool(counts["recovered"]))
        outcomes["worlds_with_conflict"] += int(bool(counts["conflict"]))
        outcomes["worlds_all_unresolved"] += int(counts["unresolved"] == counts.total())
        matches[old["match"]] += 1
        if old.get("outcome") == "compared":
            evidence = old["evidence"]
            _require(evidence["prior_unpaired"] == counts.total())
            outcomes["old_worlds_with_recovery"] += int(bool(evidence["resolved"]))
            for key in ("resolved", "unresolved", "conflicts"):
                outcomes[key] += evidence[key]
        else:
            outcomes["uncompared"] += counts.total()
    legacy = {k: outcomes[k] for k in ("resolved", "unresolved", "conflicts", "uncompared")}
    _require(len(initial) == 1 and sum(legacy.values()) == states.total())
    return {
        "worlds": len(tapes),
        "distinct_replies": len(replies),
        "requests": states.total(),
        "visible_pairs": outcomes["visible_pairs"],
        "legacy": {
            "match": dict(sorted(matches.items())),
            "worlds_with_recovery": outcomes["old_worlds_with_recovery"],
            **legacy,
        },
        "recovery": {
            "worlds_with_recovery": outcomes["worlds_with_recovery"],
            "worlds_with_conflict": outcomes["worlds_with_conflict"],
            "worlds_all_unresolved": outcomes["worlds_all_unresolved"],
            "state": {k: states[k] for k in _STATES},
        },
    }


def report(capture):
    tapes = driver.load(capture)
    return {
        "version": 1,
        "capture": driver.CAPTURE,
        "synthetic": True,
        "reconstructed": ["client_receipts", "followup_hint_if_applicable", "turns"],
        "model_calls": 0,
        "live_queries": 0,
        "arms": {action: _arm(tapes, action) for action in _ACTIONS},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            raise ValueError("choose a fresh output file")
        result = report(args.capture)
        payload = json.dumps(result, allow_nan=False, indent=2)
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(payload + "\n")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, RecursionError):
        parser.exit(2, "Could not verify synthetic cart recovery.\n")
    print(json.dumps(result["arms"]))


if __name__ == "__main__":
    main()
