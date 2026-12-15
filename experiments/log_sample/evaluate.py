"""Collect every policy's transcript before verifying its evidence against the synthetic poll."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict
from itertools import combinations
from types import SimpleNamespace

from triage import matched_bounds as bounds
from triage import remediate, sample_match
from triage.kube import KubeResult
from triage.symptom_scope import MARKER
from triage.trajectory import observation_events

from . import backend, policy


def observe(poll, seconds):
    body = "\n".join(json.dumps(row, allow_nan=False) for row in poll)
    snapshots = []

    def keep(stats, rows, logs):
        stats["seconds"] = seconds
        snapshots.append((stats, sample_match.Sample(stats, rows, logs), rows))

    remediate.observe(
        SimpleNamespace(_run=lambda *_: KubeResult(True, body)),
        "synthetic",
        min_seconds=0,
        max_seconds=0,
        on_sample=keep,
    )
    if len(snapshots) != 1:
        raise ValueError("invalid simulated observation")
    return snapshots[0]


def collect(name, context, fetch, *, choose=policy.choose):
    """There is no access here to the poll, its index, or the retrospective evaluator."""
    pages, transcript = (), []
    for _ in range(policy.BUDGET):
        action = choose(name, context, pages)
        if action is None:
            break
        reply = fetch(action)
        pages = (*pages, backend.visible(reply))
        transcript.append(reply)
    if not pages or choose(name, context, pages) is not None:
        raise ValueError("invalid query budget")
    return transcript


def _record(stats, replies):
    messages = [{"role": "user", "content": MARKER + remediate.describe(stats, checkout=True)}]
    calls = []
    for i, reply in enumerate(replies, 1):
        cid = f"query-{i}"
        fn = {"name": "fetch_pod_logs", "arguments": json.dumps(reply.params)}
        messages.append({"role": "assistant", "tool_calls": [{"id": cid, "function": fn}]})
        messages.append({"role": "tool", "tool_call_id": cid, "content": reply.text})
        calls.append(
            {
                "tool_name": fn["name"],
                "tool_call_id": cid,
                "result": {"data": reply.text, "status": reply.status},
            }
        )
    answer = json.dumps({"root_causes": []})
    messages.append({"role": "assistant", "content": answer})
    return {"before": stats, "messages": messages, "tool_calls": calls, "result": answer}


def _public(stats):
    return {
        key: stats[key]
        for key in (
            "requests",
            "slow_180ms",
            "checkout_attempts",
            "checkout_p50_ms",
            "p50_ms",
            "p90_ms",
            "p99_ms",
        )
    }


def _verify(stats, index, replies):
    # Run the same join as a local review, including retroactive withdrawal of conflicting IDs.
    record = _record(stats, replies)
    events = observation_events(record)
    if not events or len(events) != len(replies):
        raise ValueError("could not join simulated replies")
    seen, pages = sample_match._collect(record, events)
    if len(pages) != sum(reply.status == "success" for reply in replies):
        raise ValueError("lost a visible log page")
    matched = []
    visible = []
    for req, (_, item, _) in seen.items():
        if item is not None:
            summary = (item.path == remediate.CHECKOUT, item.ms)
            visible.append(summary)
            if index.classify(req, item, stats["requests"]) == "matched":
                matched.append(summary)
    # This check must not receive the private cross-tabulation or any sample fingerprints.
    public = _public(stats)
    proof = bounds.infer(public, matched)
    counts_only = bounds.infer({k: v for k, v in public.items() if not k.endswith("_ms")}, matched)
    if proof is None or counts_only is None:
        raise ValueError("inconsistent subset")
    # A deliberately naive comparison, never used as a certificate.
    slow = [order for order, ms in visible if ms >= 180]
    reply = replies[-1]
    bodies = [set(backend.split_output(r.text)[0].splitlines()) for r in replies]
    return {
        "new_lines": len(bodies[-1].difference(*bodies[:-1])),
        "query": asdict(reply.query),
        "page": asdict(backend.visible(reply)),
        "bytes": len(reply.text.encode("utf8")),
        "seen": len(visible),
        "matched": len(matched),
        "matched_slow": sum(ms >= 180 for _, ms in matched),
        "without_ranks": counts_only["decision"],
        "naive": "unknown" if not slow else "yes" if all(slow) else "no",
        **proof,
    }


def _ablate(stats, index, replies, path, start):
    """All subsets of the retrieved pages. Hold their contents fixed, not future query choices."""
    candidates = range(1, len(replies) + 1)
    decisions = {(): start}
    for size in candidates:
        for keys in combinations(candidates, size):
            decisions[keys] = (
                path[size - 1]
                if keys == tuple(range(1, size + 1))
                else _verify(stats, index, [replies[i - 1] for i in keys])
            )
    final = path[-1]["decision"]
    minimal = []
    if final != "unknown":
        for keys, observation in decisions.items():
            if observation["decision"] == final and not any(set(alt) <= set(keys) for alt in minimal):
                minimal.append(list(keys))
    proof = {
        "first_decisive": next(
            (
                len(k)
                for k, v in decisions.items()
                if k == tuple(range(1, len(k) + 1)) and v["decision"] != "unknown"
            ),
            None,
        ),
        "minimal_supports": minimal,
        "necessary": [i for i in candidates if minimal and all(i in alt for alt in minimal)],
        "changed_after_removal": [
            i for i in candidates if decisions[tuple(j for j in candidates if j != i)]["decision"] != final
        ],
    }
    return proof, list(decisions.values())


def evaluate(api, world, *, arms=policy.POLICIES, choose=policy.choose):
    stats, index, rows = observe(world["poll"], world["seconds"])
    context = policy.Context(stats["seconds"], world["delay"], stats["slow_180ms"])
    with backend.source(api, world["stream"], context.seconds + context.delay, world["limit"]) as fetch:
        transcripts = {key: collect(key, context, fetch, choose=choose) for key in arms}
    baseline = transcripts["moving"][0]
    if any(replies[0] != baseline for replies in transcripts.values()):
        raise ValueError("unpaired first query")
    start = bounds.infer(_public(stats), [])
    paths = {
        key: [_verify(stats, index, replies[:i]) for i in range(1, len(replies) + 1)]
        for key, replies in transcripts.items()
    }

    evidence, checks = _ablate(stats, index, transcripts["adaptive"], paths["adaptive"], start)
    # Only now open the held-back route assignments for evaluation.
    slow = [r.path == remediate.CHECKOUT for r in rows if r.took_ms >= 180]
    truth = "unknown" if not slow else "yes" if all(slow) else "no"
    for step in [start, *checks, *(s for path in paths.values() for s in path)]:
        if (
            not step
            or not step["low"] <= sum(slow) <= step["high"]
            or step["decision"] not in ("unknown", truth)
            or step.get("without_ranks", "unknown") not in ("unknown", truth)
        ):
            raise ValueError("unsafe inference")
    return {
        "requests": stats["requests"],
        "slow": len(slow),
        "slow_orders": sum(slow),
        "truth": truth,
        "initial": start,
        "adaptive_evidence": evidence,
        "paths": paths,
    }


def _pairs(worlds):
    # Only after all decisions, identify matched pairs by the public summary and retrieval conditions.
    groups = {}
    for key, world in worlds.items():
        stats, _, _ = observe(world["poll"], world["seconds"])
        common = (remediate.describe(stats, checkout=True), world["delay"], world["limit"])
        groups.setdefault(common, []).append(key)
    return [keys for keys in groups.values() if len(keys) == 2]


def summarize(rows, pairs, *, arms=policy.POLICIES):
    report = {}
    for arm in arms:
        paths = [r["paths"][arm] for r in rows.values()]
        scores = Counter()
        for case, path in zip(rows.values(), paths):
            truth = case["truth"]
            base, final = case["paths"]["moving"][0], path[-1]
            scores["calls"] += len(path)
            scores["no_new_lines"] += sum(not step["new_lines"] for step in path[1:])
            scores["bytes"] += sum(s["bytes"] for s in path)
            scores["shown"] += sum(s["page"]["shown"] for s in path)
            scores["matched"] += final["matched"]
            scores["matched_slow"] += final["matched_slow"]
            scores["supported"] += final["decision"] == "yes"
            scores["refuted"] += final["decision"] == "no"
            scores["unresolved"] += final["decision"] == "unknown"
            scores["new"] += base["decision"] == "unknown" and final["decision"] != "unknown"
            scores["lost"] += base["decision"] != "unknown" and final["decision"] == "unknown"
            scores["requires_ranks"] += final["without_ranks"] == "unknown" and final["decision"] != "unknown"
            scores["naive_wrong"] += final["naive"] not in ("unknown", truth)
            scores["naive_unknown"] += final["naive"] == "unknown"
        scores["complete_pairs"] = sum(
            all(rows[key]["paths"][arm][-1]["decision"] != "unknown" for key in keys) for keys in pairs
        )
        report[arm] = dict(scores)
    return report


def run(api, worlds, *, arms=policy.POLICIES, choose=policy.choose):
    results = {key: evaluate(api, world, arms=arms, choose=choose) for key, world in worlds.items()}
    pairs = [p for p in _pairs(worlds) if {results[k]["truth"] for k in p} == {"yes", "no"}]
    return {
        "version": 1,
        "opposite_pairs": pairs,
        "synthetic": True,
        "upstream": backend.pinned.SHA,
        "budget": policy.BUDGET,
        "cases": len(results),
        "labels": dict(Counter(r["truth"] for r in results.values())),
        "initially_decisive": sum(r["initial"]["decision"] != "unknown" for r in results.values()),
        "summary": summarize(results, pairs, arms=arms),
        "records": results,
    }
