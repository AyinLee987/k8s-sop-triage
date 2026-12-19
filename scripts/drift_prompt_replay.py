"""Verify isolated evidence notes at a fake completion boundary in the pinned Holmes stream."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_stream_replay as replay
from scripts import incident_stream_replay as stream
from triage import (
    decision_drift,
    drift_endpoint_followup,
    drift_log_followup,
    drift_prompt,
    endpoint_progress,
    holmes_io,
    incident_scope,
    log_precision,
)
from triage.redecision import require


def _plan(report, *, verified=False):
    """Offline expected positions only. Never passed to the observer or the input builder."""
    plan = {}
    if verified:
        for item in decision_drift.verified_actions(report):
            if item["issued"] is None:
                require(item["turn"] == report["turns"] and report["last"] == "answer")
                continue
            n, t = item["issued"], item["turn"]
            require(type(t) is int and 0 < t < report["turns"])
            require(type(n) is int and 1 <= n <= report["calls"] and n not in plan.setdefault(t + 1, {}))
            require(item["verified_from"] == t + int(item["verified_by"] == "reply"))
            plan[t + 1][n] = (item["kind"], item)
        return plan
    for key, kind in (("filter_checks", "filter"), ("status_pages", "status")):
        for row in report.get(key, ()):
            n, t, v = row["issued"], row["turn"], row["visible_from"]
            require(all(type(i) is int for i in (n, t, v)) and 0 < t < v <= report["turns"])
            require(1 <= n <= report["calls"] and n not in plan.setdefault(v, {}))
            plan[v][n] = (kind, row)
    return plan


def _include_endpoints(plan, history, report):
    """Check the lab inputs independently of the observer's state and ranking.

    This oracle is intentionally strict: the replay must fit all expected
    notes. The live reader instead keeps the original errors on overflow.
    """
    first = {
        (v["turn"], v["issued"]): v
        for v in decision_drift.first_verified(report)
        if v["kind"] in ("address_index", "nested_port_iteration")
    }
    if not first:
        return
    decisions = [i for i, msg in enumerate(history) if msg["role"] == "assistant"]
    require(len(decisions) == report["turns"])
    for t, index in enumerate(decisions, 1):
        expected = {}
        for group in endpoint_progress.at_decision(history[:index], observe_counts=True):
            for e in group["errors"]:
                v = first.get((e["turn"], e["issued"]))
                if not v or e["visible_from"] >= t:
                    continue
                require(e["visible_from"] == v["verified_from"])
                eligible = []
                for p in group["pages"]:
                    if p["turn"] >= e["visible_from"]:
                        eligible.append(p)
                    elif not p["missing"]:
                        eligible.clear()
                        break
                if not eligible:
                    continue
                rank = min((len(p["missing"]), p["visible_from"]) for p in eligible)
                for p in eligible:
                    if p["visible_from"] != t or (len(p["missing"]), t) != rank:
                        continue
                    require(p["turn"] == t - 1 and p["issued"] > e["issued"])
                    key = (p["issued"], tuple(p["fields"]), tuple(p["missing"]), p["ready_label"])
                    expected.setdefault(key, []).append({k: v[k] for k in ("turn", "issued", "kind")})
        for (n, fields, missing, ready), origins in sorted(expected.items()):
            batch = plan.setdefault(t, {})
            kind, pages = batch.setdefault(n, ("endpoint_followup", []))
            require(kind == "endpoint_followup")
            pages.append(
                {
                    "issued": n,
                    "fields": list(fields),
                    "missing": list(missing),
                    "ready_label": ready,
                    "origins": sorted(origins, key=lambda v: v["issued"]),
                }
            )


def _include_logs(plan, history, report):
    """Compare incremental observations with the complete, first-batch report."""
    first = decision_drift.first_verified(report)
    for p in drift_log_followup.trace(history, first):
        require(p["prior_turn"] < p["prior_visible_from"] <= p["turn"] < p["visible_from"] <= report["turns"])
        require(1 <= p["prior_issued"] < p["issued"] <= report["calls"])
        kind, pages = plan.setdefault(p["visible_from"], {}).setdefault(p["issued"], ("log_followup", []))
        require(kind == "log_followup")
        pages.append(p)


def _include_scope(plan, history):
    """Find the first positive prefix independently of the delivery guard."""
    turns = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    for t, index in enumerate(turns[1:], 2):
        rows = history[:index]
        example = incident_scope.review(rows, verify_rows=True)
        if not example:
            continue
        stats = example["measurement"]
        if not stats["slow_checkout_not_failed_min"] or not stats["slow_without_http_5xx_min"]:
            return
        src = example["source"]
        require(example["through_turn"] == t - 1 and src["visible_from"] == t)
        n = src["issued"]
        batch = plan.setdefault(t, {})
        batch[n] = ("symptom_scope", (batch.get(n), example))
        return


def _verify_input(original, actual, numbers, expected):
    require(len(original) == len(actual))
    notes = []
    seen = set()
    for old, new in zip(original, actual, strict=True):
        if holmes_io._same_json(old, new):
            continue
        require(old["role"] == "tool" and type(old.get("content")) is str)
        n = numbers[old["tool_call_id"]]
        require(n in expected and n not in seen)
        seen.add(n)
        kind, page = expected[n]
        scope = None
        if kind == "symptom_scope":
            require(old["name"] == "fetch_pod_logs")
            previous, scope = page
            require(scope["source"]["issued"] == n)
            kind, page = previous or (None, None)
        if kind is None:
            require(scope)
            suffix = ""
        elif kind in ("filter", "status"):
            require(old["name"] == "fetch_pod_logs")
            text = drift_prompt._origin(page) if kind == "filter" else drift_prompt._status(page)
            suffix = "\n\n" + drift_prompt._MARK + text
        elif kind == "log_followup":
            require(old["name"] == "fetch_pod_logs")
            suffix = "\n\n" + drift_prompt._VERIFIED + drift_log_followup.notes(page)[n]
        elif kind == "endpoint_followup":
            suffix = "\n\n" + drift_prompt._VERIFIED + drift_endpoint_followup._notes(page)[n]
        else:
            require(page["kind"] == kind and page["issued"] == n)
            suffix = "\n\n" + drift_prompt._VERIFIED + drift_prompt._verified_text(page)
        if suffix:
            notes.append({"issued": n, "kind": kind, "added_bytes": len(suffix.encode("utf8"))})
        if scope:
            text = "\n\n" + drift_prompt._SCOPE + drift_prompt._scope_text(scope)
            notes.append({"issued": n, "kind": "symptom_scope", "added_bytes": len(text.encode("utf8"))})
            suffix += text
        target = {k: v for k, v in old.items() if k != "token_count"}
        target["content"] += suffix
        require(holmes_io._same_json(target, new))
    require(seen == set(expected))
    require(sum(r["added_bytes"] for r in notes) <= 1024)
    return sorted(notes, key=lambda r: r["issued"])


class _Replay(replay._Replay):
    def __init__(
        self,
        history,
        archive,
        expected,
        *,
        verified=False,
        endpoint_followup=False,
        log_followup=False,
        symptom_scope=False,
    ):
        super().__init__(history, archive)
        self.plan = _plan(expected, verified=verified)
        if endpoint_followup:
            require(verified)
            _include_endpoints(self.plan, history, expected)
        if log_followup:
            require(verified)
            _include_logs(self.plan, history, expected)
        if symptom_scope:
            require(verified)
            _include_scope(self.plan, history)
        self.numbers = {key: i for i, key in enumerate(self.requests, 1)}
        self.edits = []

    def _complete(self, *, messages, stream, **kwargs):
        turn = self.calls + 1
        expected = self.history[: len(messages)]
        edits = _verify_input(expected, messages, self.numbers, self.plan.get(turn, {}))
        if edits:
            self.edits.append({"turn": turn, "changes": edits})
        # Responses are frozen. Never invent an outcome for a changed tool request.
        return super()._complete(messages=expected, stream=stream, **kwargs)


def reproduce(source, *, verified=False, endpoint_followup=False, log_followup=False, symptom_scope=False):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    trial = stream.loop._compile(
        source,
        True,
        shadow=True,
        log_prompt=not verified,
        verified_prompt=verified,
        endpoint_followup=endpoint_followup,
        log_followup=log_followup,
        symptom_scope=symptom_scope,
    )
    same, checks = Counter(), Counter()
    edits = []
    for label, h, a in stream.trial.histories():
        expected = decision_drift.locate(h, compacted=False)
        require(expected and expected["last"] == "answer")
        before = stream._Replay(h, a)
        after = _Replay(
            h,
            a,
            expected,
            verified=verified,
            endpoint_followup=endpoint_followup,
            log_followup=log_followup,
            symptom_scope=symptom_scope,
        )
        counts = before.drive(plain)
        require(before.observer is None and after.drive(trial) == counts)
        require(after.observer and after.observer.observed == after.calls)
        require(before.issued == after.issued and before.receipts == after.receipts)
        require(all("seen_verified" in step for step, _ in after.observer.steps))
        checks.update(replay.check(after.observer.steps, expected))
        require([e["turn"] for e in after.edits] == sorted(after.plan))
        edits.extend({"run": label, **r} for r in after.edits)
        same.update(counts)
    require(same["runs"] == len(stream.trial.trajectory_cost.FILES))
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": stream.loop._VERSIONS,
        "live_model_calls": 0,
        "live_tool_calls": 0,
        "same_per_arm": same,
        "checked": checks,
        "temporary_inputs": edits,
        **({"mode": "verified_with_endpoints" if endpoint_followup else "verified"} if verified else {}),
        **({"log_followup": True} if log_followup else {}),
        **({"symptom_scope": True} if symptom_scope else {}),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--verified", action="store_true", help="Only the last batch's verified actions")
    parser.add_argument(
        "--endpoint-followup", action="store_true", help="Add endpoint field observations to the verified arm"
    )
    parser.add_argument(
        "--log-followup", action="store_true", help="Include displayed evidence for initial log time errors"
    )
    parser.add_argument(
        "--symptom-scope", action="store_true", help="Separate a checkout refusal from aggregate latency once"
    )
    args = parser.parse_args()
    try:
        data = reproduce(
            args.source,
            verified=args.verified or args.endpoint_followup or args.log_followup or args.symptom_scope,
            symptom_scope=args.symptom_scope,
            log_followup=args.log_followup,
            endpoint_followup=args.endpoint_followup,
        )
    except Exception:  # noqa: BLE001 - never print a raw provider message
        parser.exit(2, "Unable to verify temporary model input.\n")
    print(json.dumps(data, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
