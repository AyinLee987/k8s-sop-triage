"""Compare real, pinned Holmes choice boundaries with the unmodified archive and offline locator.

Use the isolated SDK setup in DECISION_DRIFT.md. Only the responses, never
the commands, come from the archive. The observer is given no future data.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from importlib.metadata import version
from pathlib import Path

from scripts import drift_receipts
from scripts import incident_stream_replay as stream
from triage import (
    decision_drift,
    decision_windows,
    drift_prompt,
    drift_review_logs,
    drift_self_review,
    holmes_io,
    log_precision,
)
from triage.decision_drift_observer import DriftObserver
from triage.redecision import require


class _Probe(DriftObserver):
    def __init__(self, *args, **opts):
        super().__init__(*args, **opts)
        self.steps = []

    def choose(self, history, message, *, compacted, tools):
        selected = super().choose(history, message, compacted=compacted, tools=tools)
        require(selected is message and self.position is None and self.current is not None)
        require(holmes_io._same_json(self.current["turn"], len(self.steps) + 1))
        self.steps.append(
            (
                {
                    **self.current,
                    "seen_issue": self.first_issue,
                    "seen_with_time": self.first_with_time,
                    "seen_action": self.first_action,
                    "seen_verified": self.first_verified,
                },
                self.first,
            )
        )
        return selected


class _Replay(stream._Replay):
    def _capture(self, *args, **kwargs):
        require(self.observer is None)
        self.observer = _Probe(*args, **kwargs)
        return self.observer


class _ReceiptReplay(_Replay):
    """Read the live boundary before the next frozen model response has been released."""

    def __init__(self, history, archive):
        super().__init__(history, archive)
        self.batches = []
        self.container_batches = []
        self.metadata_batches = []
        self.self_reviews = []
        self.log_reviews = []

    def _complete(self, *, messages, stream, **kwargs):
        if self.calls:
            current = self.observer.first_verified_after_replies(messages, compacted=False)
            require(current is not None)
            self.batches.append(current)
            fields = self.observer.first_container_followup(messages, compacted=False)
            require(fields is not None)
            self.container_batches.append(fields)
            metadata = self.observer.first_metadata_followup(messages, compacted=False)
            require(metadata is not None)
            self.metadata_batches.append(metadata)
            # A separate synthetic input copy. Do not send it to Holmes, or
            # expose the later control writer's answer to this observer.
            key = f"review-{self.calls}"
            finish = self.observer.begin_first_self_review(
                messages,
                compacted=False,
                sent=[*messages, drift_self_review.first_question()],
                request_id=key,
            )
            require(callable(finish))
            self.self_reviews.append((key, finish))
            self.log_reviews.append(_log_review(self.observer, messages, f"older-{self.calls}"))
        return super()._complete(messages=messages, stream=stream, **kwargs)


def _log_review(actor, rows, key):
    """Compare individual message slots while the original boundary is still open."""
    job = actor.prepare_first_log_review(rows, compacted=False, request_id=key)
    latest = max(i for i, m in enumerate(rows) if m["role"] == "assistant")
    requests = {r["id"]: r for m in rows if m["role"] == "assistant" for r in m["tool_calls"]}
    changed = set()
    for i, message in enumerate(rows):
        if (
            i < latest
            and message["role"] == "tool"
            and message.get("token_count", 0) > 256
            and drift_review_logs._eligible(requests[message["tool_call_id"]], message)
        ):
            changed.add(i)
    if not changed:
        require(job is None)
        return None
    require(job and job["omitted_logs"] == len(changed))
    copy = job["messages"]
    require(len(copy) == len(rows) + 1)
    for i, message in enumerate(rows):
        expected = message
        if i in changed:
            expected = {**message, "content": drift_review_logs._PLACEHOLDER}
            del expected["token_count"]
        require(holmes_io._same_json(copy[i], expected))
    finish = job["bind"](rows, compacted=False, sent=copy, request_id=key)
    require(callable(finish))
    return key, finish, len(changed)


def self_review_labels(rows, full):
    """After replay only. Pair the complete reference with the original issue and arrival ranks."""
    turn, issued = drift_prompt._checked_history(rows)
    coordinates = {}
    t = 0
    for i, msg in enumerate(rows):
        if msg["role"] != "assistant":
            continue
        t += 1
        calls = msg["tool_calls"]
        replies = rows[i + 1 : i + 1 + len(calls)]
        arrivals = {r["tool_call_id"]: j for j, r in enumerate(replies, 1)}
        for position, call in enumerate(calls, 1):
            coordinates[issued[call["id"]]] = (t, position, arrivals[call["id"]])
    require(t == turn and len(coordinates) == len(issued))
    labels = defaultdict(list)
    for item in decision_drift.verified_actions(full):
        if item["issued"] is not None:
            t, pos, ref = coordinates[item["issued"]]
            require(t == item["turn"])
            labels[t].append({"position": pos, "receipt": ref, "kind": item["kind"]})
    return dict(labels)


def check_first_self_reviews(reviews, expected, history, *, log_reviews=None):
    """Only feed synthetic controls to the previously frozen local checkers."""
    require(len(reviews) == expected["turns"] - 1 and expected["last"] == "answer")
    require(log_reviews is None or len(log_reviews) == len(reviews))
    labels = self_review_labels(history[:-1], expected)
    first = min(labels, default=None)
    totals = Counter()
    for t, (key, finish) in enumerate(reviews, 1):
        at = first if first is not None and first <= t else None
        issues = labels.get(at, [])
        body = json.dumps({"turn": at, "issues": issues})
        row = finish(body, request_id=key)
        if log_reviews is not None and log_reviews[t - 1]:
            other_key, other_finish, count = log_reviews[t - 1]
            other = other_finish(body, request_id=other_key)
            require(
                holmes_io._same_json(other, {**row, "input": "older_logs_omitted", "omitted_logs": count})
            )
            require(other_finish(body, request_id=other_key) is None)
            totals["log_review_boundaries"] += 1
            totals["log_review_without_first"] += int(at is None)
            if at == t:
                totals["log_review_at_first"] += 1
                totals["log_review_pages_at_first"] += count
        require(row["through_turn"] == t and row["state"] == "checked" and row["first_turn"] == at)
        require(row["exact_first"] is (True if at else None))
        require(row["first_issued"] == row["paired_matches"] and len(row["first_issued"]) == len(issues))
        require(finish(None, request_id=key) is None)
        totals["first_review_boundaries"] += 1
        totals["first_review_with_findings"] += int(at is not None)
        totals["first_review_earlier"] += int(at is not None and at < t)
    return totals


def check_metadata_batches(batches, expected, history, archive):
    """Compare each boundary to the independent, archive-bound table-to-jq history."""
    from scripts import (
        drift_followup,
        drift_metadata_followup,
        drift_metadata_projection,
    )
    from triage import tool_coach

    require(len(batches) == expected["turns"] - 1)
    targets = {
        (a["turn"], a["issued"])
        for a in decision_drift.first_verified(expected)
        if a["kind"] == "metadata_path"
    }
    links = []
    if targets:
        arrivals = {
            p["issued"]: (p, req, reply) for p, req, reply in tool_coach._arrivals(history, latest_only=False)
        }
        for origin in drift_metadata_followup.audit(history, archive):
            key = origin["turn"], origin["issued"]
            if key not in targets or origin["kind"] != "metadata_path":
                continue
            original = drift_followup._read(*arrivals[key[1]])
            require(original is not None)
            source = original.args
            if (
                original.state not in ("nonempty", "empty")
                or not decision_drift._namespace(source.get("namespace"))
                or source["namespace"] == "null"
            ):
                continue
            later = [p for p in origin["peers"] if p["phase"] == "later"]
            values = [p for p in later if p["same_selectors"] and p.get("values", {}).get("nonblank")]
            for p in later:
                attempt = p["turn"] == later[0]["turn"]
                found = bool(values and p in values and p["turn"] == values[0]["turn"])
                if not (attempt or found):
                    continue
                current = drift_followup._read(*arrivals[p["issued"]]).args
                shape = drift_metadata_projection.projection(current)
                links.append(
                    {
                        **{k: p[k] for k in ("turn", "issued", "visible_from", "state")},
                        "prior_turn": key[0],
                        "prior_issued": key[1],
                        "original_filter": origin["text_filter"],
                        "resource": source["kind"],
                        "projection": shape["target"],
                        **({"selected": shape["selected"]} if "selected" in shape else {}),
                        "changed_selectors": [
                            k for k in ("field_selector", "label_selector") if source.get(k) != current.get(k)
                        ],
                        "first_attempt": attempt,
                        "first_value": found,
                        **({"values": p["values"]} if p["same_selectors"] and "values" in p else {}),
                    }
                )
    links.sort(key=lambda p: (p["issued"], p["prior_issued"]))
    for turn, batch in enumerate(batches, 1):
        now = [p for p in links if p["turn"] == turn]
        require(holmes_io._same_json(batch, {"through_turn": turn, "pages": now}))
    return Counter(
        metadata_batches=len(batches),
        metadata_links=len(links),
        metadata_pages=len({p["issued"] for p in links}),
        metadata_attempts=sum(p["first_attempt"] for p in links),
        metadata_first_values=sum(p["first_value"] for p in links),
        metadata_later_values=sum(p["first_value"] and not p["first_attempt"] for p in links),
        metadata_not_projected=sum(p["projection"] == "not_projected" for p in links),
        metadata_diagnostics=sum(p["state"] == "diagnostic" for p in links),
    )


def check_container_batches(batches, expected, history):
    """Check every completed batch against the final CLI projection, including empty batches."""
    from scripts import drift_first_followup, drift_prefix_containers

    require(len(batches) == expected["turns"] - 1)
    pages = drift_prefix_containers.trace(history, expected.get("container_checks", ()))
    record = {**expected, "container_pages": pages}
    sources = drift_first_followup.project(record, decision_drift.first_verified(record))
    links = [page for source in sources for page in source.get("container_pages", ())]
    links.sort(key=lambda p: (p["issued"], p["prior_issued"]))
    seen = 0
    for turn, actual in enumerate(batches, 1):
        now = [p for p in links if p["turn"] == turn]
        require(holmes_io._same_json(actual, {"through_turn": turn, "pages": now}))
        seen += len(now)
    require(seen == len(links))
    return Counter(
        container_batches=len(batches),
        container_links=seen,
        container_pages=len({p["issued"] for p in links}),
    )


def check_batches(batches, expected, history):
    """Use the full report only after the investigation to check each earlier observation."""
    sizes = [len(m["tool_calls"]) for m in history if m.get("role") == "assistant" and m.get("tool_calls")]
    require(len(batches) == len(sizes) == expected["turns"] - 1 and expected["last"] == "answer")
    tools = [v for v in decision_drift.verified_actions(expected) if v["issued"] is not None]
    for v in tools:
        require(v["verified_from"] == v["turn"] + int(v["verified_by"] == "reply"))
    result = Counter()
    for t, (batch, size) in enumerate(zip(batches, sizes, strict=True), 1):
        available = [v for v in tools if v["turn"] <= t]
        first = [v for v in available if v["turn"] == available[0]["turn"]]
        earlier = bool(first and first[0]["turn"] < t)
        rows = [
            {
                "turn": v["turn"],
                "issued": v["issued"],
                "kind": v["kind"],
                "verified_by": v["verified_by"],
                "note": drift_prompt._verified_text(v, earlier=earlier),
            }
            for v in first
        ]
        require(holmes_io._same_json(batch, {"through_turn": t, "replies": size, "first_verified": rows}))
        result["complete_batches"] += 1
        if earlier:
            result["earlier_first"] += 1
            result["earlier_with_new_issue"] += int(any(v["turn"] == t for v in tools))
        elif first:
            newly = sum(v["verified_from"] > t for v in first)
            result["first_batches"] += 1
            result["new_first"] += int(newly == len(first))
            result["new_tie"] += int(0 < newly < len(first))
        else:
            result["no_finding_yet"] += 1
    return result


class _WindowReplay(_Replay):
    """Verify live choice-time forecasts *before* releasing each archived result."""

    def __init__(self, history, archive):
        super().__init__(history, archive)
        forecast = decision_windows.timeline(history)
        self.numbers = {}
        self.expected = {}
        self.visited = []
        turn = 0
        for item in history:
            if item["role"] != "assistant":
                continue
            turn += 1
            for req in item.get("tool_calls") or ():
                self.numbers[req["id"]] = turn
            rows = [r for r in decision_windows.through(forecast, turn) if r["turn"] == turn]
            if rows:
                self.expected[turn] = {
                    "upstream_sha": log_precision.SHA,
                    "alternative": log_precision.MODE,
                    "checks": [r for r in rows if "tail_ms" not in r],
                }

                if tails := [r for r in rows if "tail_ms" in r]:
                    self.expected[turn]["tail_checks"] = tails

    def _capture(self, *args, **kwargs):
        return super()._capture(*args, compare_windows=True, **kwargs)

    def _invoke(self, *, tool_to_call, **kwargs):
        turn = self.numbers[tool_to_call.id]
        require(self.calls == turn == self.observer.observed)
        current = self.observer.current
        require(current["turn"] == turn)
        require(holmes_io._same_json(current.get("window_comparison"), self.expected.get(turn)))
        self.visited.append(tool_to_call.id)
        return super()._invoke(tool_to_call=tool_to_call, **kwargs)

    def verified(self):
        require(self.visited == list(self.requests))
        seen = {
            step["turn"]: step["window_comparison"]
            for step, _ in self.observer.steps
            if "window_comparison" in step
        }
        require(seen.keys() == self.expected.keys())
        for turn, actual in seen.items():
            require(holmes_io._same_json(self.expected[turn], actual))
        disjoint = [p["checks"] for p in seen.values() if p["checks"]]
        tails = [p["tail_checks"] for p in seen.values() if p.get("tail_checks")]
        return Counter(
            before_invoke=len(self.visited),
            window_runs=int(bool(disjoint)),
            window_turns=len(disjoint),
            disjoint_calls=sum(map(len, disjoint)),
            tail_runs=int(bool(tails)),
            tail_turns=len(tails),
            tail_calls=sum(map(len, tails)),
        )


def check(steps, expected):
    """Check every display, including turns with no event and the first tied batch."""
    require(holmes_io._same_json(len(steps), expected["turns"]))
    # Reject invisible records before projecting the supplied timeline by turn.
    for key in (
        "events",
        "gaps",
        "column_losses",
        "endpoint_changes",
        "syntax",
        "first_issue",
        "first",
        "first_with_time",
        "first_action",
    ):
        for row in expected.get(key, []):
            require(type(row.get("turn")) is int and 1 <= row["turn"] <= len(steps))
    for page in expected.get("status_pages", ()):
        require(type(page.get("visible_from")) is int and 1 <= page["visible_from"] <= len(steps))
    require(bool(expected.get("time_checks")) == bool(expected.get("first_with_time")))
    require(
        bool(
            expected.get("column_checks")
            or expected.get("selector_checks")
            or expected.get("metadata_checks")
        )
        == bool(expected.get("first_action"))
    )
    for p in (
        *expected.get("port_checks", ()),
        *expected.get("address_checks", ()),
        *expected.get("time_checks", ()),
        *expected.get("column_checks", ()),
        *expected.get("selector_checks", ()),
    ):
        require(type(p.get("turn")) is int and 1 <= p["turn"] <= len(steps))
        if p["stage"] == "reply":
            require(type(p.get("visible_from")) is int and p["turn"] < p["visible_from"] <= len(steps))
        else:
            require(p["stage"] == "draft" and "visible_from" not in p)
    for entry in expected.get("container_checks", ()):
        coordinates = {"turn", "issued", "visible_from", "column"}
        if "field" in entry:
            require(entry["field"] == "name" and set(entry) == coordinates | {"field"})
        else:
            require(set(entry) == coordinates)
        require(all(type(entry[k]) is int and entry[k] >= 1 for k in coordinates))
        require(entry["turn"] < entry["visible_from"] <= len(steps))
    updates = Counter()
    if checks := expected.get("metadata_checks"):
        updates["metadata_runs"] += 1
        for entry in checks:
            require(type(entry.get("turn")) is int and 1 <= entry["turn"] <= len(steps))
            require("visible_from" not in entry and "page" not in entry and entry["kind"] == "metadata_path")
    if expected.get("column_checks"):
        updates["column_runs"] += 1
        prior = expected.get("first_with_time", expected["first_issue"])
        if not prior:
            updates["column_only"] += 1
        elif decision_drift.column_actions(expected)[0]["turn"] < prior[0]["turn"]:
            updates["column_earlier"] += 1
    if expected.get("selector_checks"):
        updates["selector_runs"] += 1
        prior = expected.get("first_with_time", expected["first_issue"]) + decision_drift.column_actions(
            expected
        )
        if not prior:
            updates["selector_only"] += 1
        elif min(s["turn"] for s in expected["selector_checks"] if s["stage"] == "draft") < min(
            e["turn"] for e in prior
        ):
            updates["selector_earlier"] += 1
    if expected.get("time_checks"):
        updates["time_runs"] += 1
        if not expected["first_issue"]:
            updates["time_only"] += 1
        elif expected["first_with_time"][0]["turn"] < expected["first_issue"][0]["turn"]:
            updates["time_earlier"] += 1
    # Older captures only include positions, without kinds or the verified
    # display. Never infer a display there, or accept a hole in a new capture.
    has_verified = any("seen_verified" in current for current, _ in steps)
    verified = decision_drift.verified_actions(expected) if has_verified else []
    for turn, (current, first) in enumerate(steps, 1):
        if has_verified:
            require("seen_verified" in current)
            known = [v for v in verified if v["verified_from"] <= turn]
            earliest = [v for v in known if v["turn"] == known[0]["turn"]]
            require(holmes_io._same_json(current["seen_verified"], earliest))
        require(holmes_io._same_json(current["turn"], turn))
        pages = [p for p in expected.get("status_pages", ()) if p["visible_from"] == turn]
        require(holmes_io._same_json(current.get("status_pages", []), pages))
        if pages:
            updates["status_pages"] += len(pages)
        addresses = [
            p for p in expected.get("address_checks", ()) if p.get("visible_from", p["turn"]) == turn
        ]
        require(holmes_io._same_json(current.get("address_checks", []), addresses))
        for row in addresses:
            updates["address_" + row.get("state", "draft")] += 1
        port_rows = [p for p in expected.get("port_checks", ()) if p.get("visible_from", p["turn"]) == turn]
        require(holmes_io._same_json(current.get("port_checks", []), port_rows))
        for row in port_rows:
            updates["port_" + row.get("state", "draft")] += 1
        selectors = [
            p for p in expected.get("selector_checks", ()) if p.get("visible_from", p["turn"]) == turn
        ]
        require(holmes_io._same_json(current.get("selector_checks", []), selectors))
        for entry in selectors:
            updates["selector_" + entry["stage"]] += 1
        for key in ("column_losses", "endpoint_changes"):
            changes = [p for p in expected.get(key, ()) if p["turn"] == turn]
            require(holmes_io._same_json(current.get(key, []), changes))
        metadata = [p for p in expected.get("metadata_checks", ()) if p["turn"] == turn]
        require(holmes_io._same_json(current.get("metadata_checks", []), metadata))
        for entry in metadata:
            updates["metadata_drafts"] += 1
            updates["metadata_columns"] += len(entry["metadata"])
        columns = [p for p in expected.get("column_checks", ()) if p.get("visible_from", p["turn"]) == turn]
        require(holmes_io._same_json(current.get("column_checks", []), columns))
        containers = [p for p in expected.get("container_checks", ()) if p["visible_from"] == turn]
        require(holmes_io._same_json(current.get("container_checks", []), containers))
        if "first_action" in expected or "seen_action" in current:
            seen = [e for e in decision_drift.earliest(expected) if e["turn"] <= turn]
            require(holmes_io._same_json(current.get("seen_action"), seen))
        for entry in columns:
            updates["column_" + entry["stage"]] += 1
            if entry["stage"] == "draft":
                updates["column_problems"] += len(entry["problems"])
        times = [p for p in expected.get("time_checks", ()) if p.get("visible_from", p["turn"]) == turn]
        require(holmes_io._same_json(current.get("time_checks", []), times))
        if "first_with_time" in expected or "seen_with_time" in current:
            expanded = expected.get("first_with_time", expected["first_issue"])
            require(
                holmes_io._same_json(
                    current.get("seen_with_time"), [e for e in expanded if e["turn"] <= turn]
                )
            )
        for entry in times:
            updates["time_" + entry["stage"]] += 1
            if entry.get("prior"):
                updates["time_repeat"] += 1
        observed = current.get("filter_updates", [])
        require(holmes_io._same_json(observed, drift_receipts.filter_updates(expected, turn)))
        for entry in observed:
            updates["filter_" + entry["state"]] += 1
        for key in ("terminal", "answer_evidence", "exclusion_log_checks"):
            final = expected.get(key) if turn == expected["turns"] else None
            require(holmes_io._same_json(current.get(key), final))
        if "first_issue" in expected:
            require(
                holmes_io._same_json(
                    current["syntax"], [row for row in expected["syntax"] if row["turn"] == turn]
                )
            )
            require(
                holmes_io._same_json(
                    current["seen_issue"], [row for row in expected["first_issue"] if row["turn"] <= turn]
                )
            )
        for key in ("events", "gaps"):
            require(holmes_io._same_json(current[key], [row for row in expected[key] if row["turn"] == turn]))
        require(holmes_io._same_json(first, [row for row in expected["first"] if row["turn"] <= turn]))
    return Counter(
        decisions=len(steps),
        **updates,
        affected_runs=int(bool(expected["first"])),
        tool_events=sum(row["issued"] is not None for row in expected["events"]),
        answer_events=sum(row["issued"] is None for row in expected["events"]),
        field_gaps=len(expected["gaps"]),
        **({"terminal_checks": 1} if "terminal" in expected else {}),
        **(
            {"exclusion_checks": len(expected["exclusion_log_checks"])}
            if "exclusion_log_checks" in expected
            else {}
        ),
        **({"answer_sources": 1} if "answer_evidence" in expected else {}),
        **({"invalid_arguments": len(expected["syntax"])} if expected.get("syntax") else {}),
        **({"with_issue": 1} if expected.get("first_issue") else {}),
    )


def reproduce(source, *, compare_windows=False, after_replies=False):
    require(not (compare_windows and after_replies))
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    observed = stream.loop._compile(source, True, shadow=True)
    same, checked = Counter(), Counter()
    for _, history, archive in stream.trial.histories():
        before = stream._Replay(history, archive)
        replay = _WindowReplay if compare_windows else _ReceiptReplay if after_replies else _Replay
        after = replay(history, archive)
        counts = before.drive(plain)
        require(before.observer is None and after.drive(observed) == counts)
        require(after.observer and after.observer.observed == after.calls)
        require(before.issued == after.issued and before.receipts == after.receipts)
        expected = decision_drift.locate(history, compacted=False)
        require(expected and expected["last"] == "answer")
        require(all("seen_verified" in step for step, _ in after.observer.steps))
        checked.update(check(after.observer.steps, expected))
        if compare_windows:
            checked.update(after.verified())
        if after_replies:
            checked.update(check_batches(after.batches, expected, history))
            checked.update(
                check_first_self_reviews(after.self_reviews, expected, history, log_reviews=after.log_reviews)
            )
            checked.update(check_container_batches(after.container_batches, expected, history))
            checked.update(check_metadata_batches(after.metadata_batches, expected, history, archive))
        same.update(counts)
    require(same["runs"] == len(stream.trial.trajectory_cost.FILES))
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": stream.loop._VERSIONS,
        "live_model_calls": 0,
        "live_tool_calls": 0,
        "same_per_arm": same,
        "checked": checked,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument(
        "--after-replies", action="store_true", help="Verify earliest findings at every complete tool batch"
    )
    mode.add_argument(
        "--compare-windows",
        action="store_true",
        help="Also verify issue-time executor predictions before each simulated invocation",
    )
    args = cli.parse_args(argv)
    try:
        result = reproduce(
            args.source, compare_windows=args.compare_windows, after_replies=args.after_replies
        )
    except Exception:  # noqa: BLE001 - SDK or input exceptions can contain raw messages
        cli.exit(2, "Could not verify the original and observed investigation loops.\n")
    print(json.dumps(result, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
