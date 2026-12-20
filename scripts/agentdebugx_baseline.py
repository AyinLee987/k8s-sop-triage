"""Run the original AgentDebugX local heuristic on Who&When without an API.

Isolated CLI only. Use the two pinned public repository archives. This adapter
is ours. Do not import or execute any code from the trajectory dataset.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

CODE = "3e2539ddb03fa60ba20639027bb1e841475778e108919eaffcea483cc9ab8590"
DATA = "2bff7c807027e9b444984450873bbd4136c42953b3e9bb7533cd86fba5e1fc98"
GROUPS = {"Algorithm-Generated": 126, "Hand-Crafted": 58}
KEYS = ("agent_match", "exact_step", "near_step", "both_exact", "both_near")
PUBLISHED = (26, 3, 12, 3, 5)


def pinned(path, source):
    """Pin the selected tree, independent of compression and archive timestamps."""
    files = {}
    with zipfile.ZipFile(path) as z:
        for item in z.infolist():
            if item.is_dir():
                continue
            tail = item.filename.partition("/")[2]
            if source:
                if not tail.startswith("src/agentdebug/"):
                    continue
                tail = tail[4:]
            elif not (tail.startswith("Who&When/") and tail.endswith(".json")):
                continue
            if tail in files or item.file_size > 16_000_000 or len(files) >= 200:
                raise ValueError("invalid archive entry")
            files[tail] = z.read(item)
    digest = hashlib.sha256()
    for key in sorted(files):
        digest.update(key.encode() + b"\x00" + hashlib.sha256(files[key]).digest())
    if digest.hexdigest() != (CODE if source else DATA):
        raise ValueError("unexpected public tree")
    return files


def adapter(record, identifier):
    """Project a positive allow-list. Humans stay in the original index space."""
    return {
        "trace_id": identifier,
        "goal": record["question"],
        "metadata": {"ground_truth": record["ground_truth"]},
        "events": [
            {
                "trace_id": identifier,
                "step_index": i,
                "agent_name": event.get("name") or event["role"],
                "output": event["content"],
            }
            for i, event in enumerate(record["history"])
        ],
    }


def observations(files):
    tasks = {}
    gold = {}
    for group, count in GROUPS.items():
        for i in range(1, count + 1):
            label = f"{group}/{i}"
            record = json.loads(files[f"Who&When/{label}.json"])
            task = adapter(record, f"trace-{len(tasks) + 1}")
            step = int(record["mistake_step"])
            if not 0 <= step < len(task["events"]) or not record["mistake_agent"]:
                raise ValueError("invalid step or agent")
            tasks[label] = task
            gold[label] = {"mistake_agent": record["mistake_agent"], "mistake_step": step}
    return tasks, gold


def predict(tasks):
    from agentdebug.diagnose.pipeline import DiagnosePipeline
    from agentdebug.schema.models import AgentTrajectory

    pipeline = DiagnosePipeline.local_default()
    guesses = {}
    for key, task in tasks.items():
        result = pipeline.run(AgentTrajectory(**task))
        if result.attribution.method != "heuristic":
            raise ValueError("unexpected attribution method")
        hypotheses = result.attribution.hypotheses
        guesses[key] = (hypotheses[0].agent_name, hypotheses[0].step_index) if hypotheses else None
    return guesses


def evaluate(tasks, gold, guesses):
    from agentdebug.diagnose.attribute.attribution import (
        Blame,
        _norm_agent,
        _score_against_optional_gold,
    )
    from agentdebug.schema.models import AgentTrajectory

    if tasks.keys() != gold.keys() or tasks.keys() != guesses.keys():
        raise ValueError("missing record")
    totals = {name: Counter() for name in [*GROUPS, "all", "speaker_mismatch"]}
    for key, task in tasks.items():
        agent = _norm_agent(gold[key]["mistake_agent"])
        speaker = _norm_agent(task["events"][gold[key]["mistake_step"]]["agent_name"])
        buckets = [key.split("/")[0], "all"]
        if not (agent and speaker and (agent in speaker or speaker in agent)):
            buckets.append("speaker_mismatch")
        pred = guesses[key]
        row = Counter(traces=1, abstain=int(pred is None))
        if pred is not None:
            blame = Blame(
                span_id=None, agent_name=pred[0], step_index=pred[1], confidence=1.0, rationale="scoring only"
            )
            trace = AgentTrajectory(trace_id=task["trace_id"], metadata=gold[key])
            scores = _score_against_optional_gold(trace, blame)
            if not scores or scores.keys() != set(KEYS):
                raise ValueError("unexpected score keys")
            row.update(scores)
        for bucket in buckets:
            totals[bucket].update(row)
    return {
        name: {"traces": c["traces"], "abstain": c["abstain"], "hits": [c[k] for k in KEYS]}
        for name, c in totals.items()
    }


def run(code, data, folder):
    source = pinned(code, True)
    tasks, gold = observations(pinned(data, False))
    for relative, content in source.items():
        dst = folder / relative
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(content)
    sys.path.insert(0, str(folder))
    try:
        guesses = predict(tasks)
        again = predict(dict(reversed(tasks.items())))
        if guesses != again:
            raise ValueError("prediction depends on order")
        report = evaluate(tasks, gold, guesses)
    finally:
        sys.path.pop(0)
    report["delta_vs_paper"] = [n - x for n, x in zip(report["all"]["hits"], PUBLISHED, strict=True)]
    report["predictions_sha256"] = hashlib.sha256(json.dumps(guesses, sort_keys=True).encode()).hexdigest()
    return report


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system"}:
        raise RuntimeError("unexpected external action")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("data", type=Path)
    parser.add_argument("--deps", type=Path, help="isolated directory with pydantic and httpx")
    args = parser.parse_args()
    if not sys.flags.isolated:
        parser.error("use python -I -B")
    sys.addaudithook(offline)
    if args.deps:
        sys.path.append(str(args.deps.resolve(strict=True)))
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(args.source, args.data, Path(tmp)), indent=2))
