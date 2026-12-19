"""Across completed batches, separate repeating a request from repeating a verified defect."""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision, tool_coach_replay
from triage import decision_drift, drift_prompt, drift_self_review, query_review
from triage.redecision import require

_LOG = "fetch_pod_logs"


def _key(fn):
    text = fn["arguments"]
    sent = query_review._object(text)
    if sent is None:
        return fn["name"], "raw", text
    return fn["name"], "json", json.dumps(sent, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _scope(tool, args):
    # Explicitly absent options differ from explicit nulls. Never use
    # reconstructed arguments to establish original target equality.
    if args is None:
        return None
    if tool == _LOG:
        fields = ("namespace", "pod_name", "start_time", "end_time", "filter", "exclude_filter")
    else:
        fields = ("namespace", "kind", "label_selector", "field_selector", "filter_pattern")
    if not all(type(args.get(k)) is str and args[k] for k in fields[:2]):
        return None
    if not all(args.get(k) is None or type(args[k]) is str for k in fields):
        return None
    return tuple((k, args[k]) for k in fields if k in args)


def _field_keys(item, args, reason):
    """Never use a column number alone. Keys are ephemeral and stay local."""
    if reason == "invalid_arguments":
        if item.get("field") and item.get("problem"):
            yield item["field"], item["problem"]
        return
    require(args is not None)
    if reason == "literal_log_time":
        for k in item["fields"]:
            yield (k,)
    elif reason == "invalid_field_selector":
        yield "field_selector", args["field_selector"]
    elif reason == "empty_by_construction":
        yield args["filter"], args["exclude_filter"]
    elif reason in ("address_index", "nested_port_iteration"):
        # Both checkers establish the particular invalid access, not just a jq error code.
        yield (reason,)
    elif reason in ("metadata_path", "invalid_column_path", "container_index"):
        columns = args["columns"].split(",")
        if reason == "container_index":
            positions = [item]
        else:
            positions = item["metadata" if reason == "metadata_path" else "problems"]
        for pos in positions:
            number = pos["column"]
            require(1 <= number <= len(columns))
            yield (columns[number - 1].partition(":")[2],)
    else:
        raise ValueError("unsupported verified issue")


@dataclass(frozen=True, repr=False)
class Finding:
    turn: int
    issued: int
    visible: int
    draft: bool
    request: tuple
    families: frozenset
    fields: frozenset
    scope: tuple | None
    cited: frozenset


def _finding(item, fn):
    tool = fn["name"]
    args = query_review._object(fn["arguments"])
    reasons = set(drift_self_review._reasons(item)) - {"repeated_address_access"}
    require(reasons and item["verified_by"] in ("draft", "reply"))
    families = frozenset((tool, r) for r in reasons)
    fields = frozenset((tool, r, key) for r in reasons for key in _field_keys(item, args, r))
    visible = max(item["turn"] + 1, item["verified_from"])
    return Finding(
        item["turn"],
        item["issued"],
        visible,
        item["verified_by"] == "draft",
        _key(fn),
        families,
        fields,
        _scope(tool, args),
        frozenset(item.get("prior", ())),
    )


def _relations(current, previous):
    shared = current.fields & previous.fields
    return {
        "same_request": current.request == previous.request,
        "same_family": bool(current.families & previous.families),
        "same_field": bool(shared),
        "same_field_and_scope": bool(
            shared and current.scope is not None and current.scope == previous.scope
        ),
    }


def _links(current, earlier):
    links = defaultdict(set)
    for p in earlier:
        if p.visible > current.turn or p.turn >= current.turn:
            continue
        for k, matched in _relations(current, p).items():
            if matched:
                links[k].add(p.issued)
    return links


def _summarize(facts, repeats):
    counts = Counter(actions=len(facts), batches=len({f.turn for f in facts}), affected=int(bool(facts)))
    turns = defaultdict(set)
    covered = set()
    if not facts:
        return counts
    by_id = {p.issued: p for p in facts}
    require(len(by_id) == len(facts))
    first = min(p.turn for p in facts)
    for p in facts:
        counts["draft" if p.draft else "reply"] += 1
        counts["action_with_same_earlier_request"] += p.issued in repeats
        counts["unknown_field"] += not p.fields
        counts["same_field_parallel_peer"] += any(
            q.turn == p.turn and q.issued != p.issued and bool(q.fields & p.fields) for q in facts
        )
        links = _links(p, facts)
        for k, prior in links.items():
            counts[k] += 1
            turns[k].add(p.turn)
            counts[k + ("_draft" if p.draft else "_reply")] += 1
            counts[k + "_next"] += any(by_id[n].turn + 1 == p.turn for n in prior)
            counts[k + "_from_first"] += any(by_id[n].turn == first for n in prior)
        if links.get("same_field"):
            covered.update(links["same_field"])
            counts["field_already_cited"] += bool(p.cited & links["same_field"])
            types = {r for n in links["same_field"] for _, r, _ in (p.fields & by_id[n].fields)}
            require(types and types <= set(drift_self_review._KINDS))
            counts.update("same_field_reason_" + r for r in types)
            if not p.cited & links["same_field"]:
                counts.update("uncited_reason_" + r for r in types)
            counts["field_prior_reply"] += any(not by_id[n].draft for n in links["same_field"])
            counts["field_after_unflagged_batch"] += all(q.turn != p.turn - 1 for q in facts)
            counts["field_previous_issue_batch"] += any(
                by_id[n].turn == max(q.turn for q in facts if q.turn < p.turn) for n in links["same_field"]
            )
            counts["field_but_changed_request"] += p.issued not in repeats
            if not links.get("same_field_and_scope"):
                known = p.scope is not None and all(by_id[n].scope is not None for n in links["same_field"])
                counts["field_scope_changed" if known else "field_scope_unknown"] += 1
        if links.get("same_family") and not links.get("same_field"):
            counts["family_without_field_match"] += 1
    for k, v in turns.items():
        counts[k + "_batches"] = len(v)
        counts[k + "_runs"] = 1
    counts["first_actions_revisited"] = sum(by_id[i].turn == first for i in covered)
    counts["first_actions"] = sum(p.turn == first for p in facts)
    counts["first_runs_revisited"] = int(counts["first_actions_revisited"] > 0)
    return counts


def _freeze(history):
    require(history[-1]["role"] == "assistant" and not history[-1].get("tool_calls"))
    through, numbers = drift_prompt._checked_history(history[:-1])
    starts = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    require(through + 1 == len(starts))
    seen = set()
    repeats = set()
    facts = []
    drafts = []
    for turn, i in enumerate(starts[:-1], 1):
        calls = {numbers[c["id"]]: c["function"] for c in history[i]["tool_calls"]}
        now = {n: _key(fn) for n, fn in calls.items()}
        repeats.update(n for n, key in now.items() if key in seen)
        seen.update(now.values())
        pending = decision_drift.pending(history[: i + 1], compacted=False)
        require(pending and pending["turn"] == turn)
        drafts.extend(
            _finding(a, calls[a["issued"]])
            for a in decision_drift.verified_actions(pending)
            if a["turn"] == turn and a["issued"] is not None
        )
        done = decision_drift._completed_actions(history[: starts[turn]], turn)
        facts.extend(_finding(a, calls[a["issued"]]) for a in done)
    require([p for p in facts if p.draft] == drafts)
    report = decision_drift.locate(history, compacted=False)
    require(report and report["last"] == "answer")
    by_id = {
        numbers[c["id"]]: c["function"]
        for m in history
        if m["role"] == "assistant"
        for c in m.get("tool_calls") or ()
    }
    require(
        facts
        == [
            _finding(a, by_id[a["issued"]])
            for a in decision_drift.verified_actions(report)
            if a["issued"] is not None
        ]
    )
    return facts, repeats


def audit(history):
    facts, repeats = _freeze(history)
    counts = _summarize(facts, repeats)
    counts.update(runs=1, repeated_requests=len(repeats), runs_with_repeated_requests=int(bool(repeats)))
    return counts


def run():
    total = Counter()
    for _, history, archive in redecision.histories():
        requests = tool_coach_replay._requests(history, archive)
        total.update(audit(history))
        total["requests"] += len(requests)
    require(total["runs"] == 24 and total["requests"] == 898 and total["actions"] == 40)
    require(total["affected"] == 18 and total["batches"] == 37 and total["first_actions"] == 21)
    return total


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - never disclose an argument
        raise SystemExit("Could not verify recurrence accounting.") from None
