"""Drive pinned AgentDebugX step localization with recorded, independent model replies.

No API client. Each next request is emitted only after replay of the exact prefix.
Only the score pass reads step labels. Run as python -I -B -S scripts/agentdebugx_steps.py.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import agentdebugx_baseline as base
from triage.holmes_io import parse_object

FROZEN = Path(__file__).resolve().parents[1] / "tests/fixtures/agentdebugx_steps.json"
N = 12
ACTOR = "gpt-6.2-sol"
JUDGE = "gpt-6.3-astra"


def check(test):
    if not test:
        raise ValueError("unexpected step localization study record")


def digest(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def select(data):
    hits = []
    for k, v in data.items():
        if k.startswith("Who&When/Algorithm-Generated/"):
            r = json.loads(v)
            if 7 <= len(r["history"]) <= 12 and len(json.dumps(r["history"], ensure_ascii=False)) <= 12000:
                hits.append(k)
    return sorted(hits, key=lambda key: hashlib.sha256(("1093|" + key).encode()).digest())[:N]


def prepare(data):
    keys = select(data)
    check(len(keys) == N)
    work = {}
    for i, key in enumerate(keys, 1):
        row = json.loads(data[key])
        trace_id = f"trial-{i:02d}"
        work[trace_id] = {
            "trace_id": trace_id,
            "goal": row["question"],
            "events": [
                {
                    "trace_id": trace_id,
                    "event_id": f"e{j}",
                    "step_index": j,
                    "agent_name": msg["name"] or msg["role"],
                    "output": msg["content"],
                }
                for j, msg in enumerate(row["history"])
            ],
        }
    return work


def exchange(text):
    start, rest = text.split("CANDIDATE A = event ")
    a, rest = rest.split("CANDIDATE B = event ")
    b, end = rest.split("Which candidate is the critical error event?")
    return (
        start
        + "CANDIDATE A = event "
        + b
        + "CANDIDATE B = event "
        + a
        + "Which candidate is the critical error event?"
        + end
    )


class Pending(BaseException):
    """Break out of upstream catch-Exception fallbacks without a synthetic answer."""

    def __init__(self, prompt):
        self.prompt = prompt


class InvalidReplay(BaseException):
    """Signal bad input without being swallowed by upstream transport retries."""


def validate(n, reply):
    check(type(reply) is dict)
    if n < 3:
        c = reply.get("confidence")
        check(type(c) in (int, float) and 0 <= c <= 1)
    if n == 0:
        check(
            set(reply)
            in (
                {"step_index", "span_id", "agent_name", "confidence"},
                {"step_index", "span_id", "agent_name", "confidence", "evidence", "rationale"},
            )
        )
        check(reply["step_index"] is None or type(reply["step_index"]) is int)
    elif n == 1:
        check(set(reply) == {"half", "confidence"} and reply["half"] in ("upper", "lower"))
    elif n == 2:
        check(set(reply) == {"agent", "step", "event_id", "confidence"} and type(reply["step"]) is int)
    else:
        check(set(reply) == {"candidate", "event_id"} and reply["candidate"] in ("A", "B"))


class Playback:
    def __init__(self, replies, reverse):
        self.replies = replies
        self.reverse = reverse
        self.prompts = []

    def complete(self, *, messages, max_tokens):
        try:
            return self._replay(messages, max_tokens)
        except Exception as exc:
            raise InvalidReplay from exc

    def _replay(self, messages, max_tokens):
        n = len(self.prompts)
        check([m["role"] for m in messages] == ["system", "user"])
        system, user = [m["content"] for m in messages]
        check(n < 4 and max_tokens == (4096, 128, 512, 256)[n])
        if n == 3 and self.reverse:
            user = exchange(user)
        prompt = f"[system]\n{system}\n\n[user]\n{user}".strip()
        self.prompts.append(prompt)
        if n == len(self.replies):
            raise Pending(prompt)
        row = self.replies[n]
        check(set(row) == {"prompt", "model", "effort", "reply"} and row["prompt"] == digest(prompt))
        check(row["model"] == (JUDGE if n == 3 else ACTOR) and row["effort"] == "ultra")
        validate(n, row["reply"])
        reply = row["reply"].copy()
        if n == 3 and self.reverse:
            reply["candidate"] = {"A": "B", "B": "A"}[reply["candidate"]]
        return SimpleNamespace(text=json.dumps(reply, ensure_ascii=False))


def run_case(task, replies, reverse=False):
    from agentdebug.diagnose.attribute.moe import analyze_aao_moe
    from agentdebug.schema.models import AgentTrajectory

    client = Playback(replies, reverse)
    obj = AgentTrajectory(**task)
    try:
        result = analyze_aao_moe(obj, llm=client, use_ground_truth_context=False)
    except InvalidReplay as exc:
        raise ValueError("invalid replay") from exc
    count = len(client.prompts)
    check(count == len(replies) and count in (3, 4))
    s = result.structure_probe
    check(s.strategy == "cascade" and len(s.decisions) == 1)
    check(s.decisions[0].selected_half in ("upper", "lower"))
    check(s.candidate.step_index in s.final_window)
    check(replies[2]["reply"]["step"] == s.candidate.step_index)
    first = replies[0]["reply"]
    check(first["step_index"] == result.global_read.step_index)
    check(first["span_id"] == result.global_read.event_id)
    check(s.candidate.event_id == f"e{s.candidate.step_index}")
    check(s.candidate.agent_name == replies[2]["reply"]["agent"])
    check(result.adjudication.verdict in ("agreement", "arbitrate->aao", "arbitrate->moe", "aao_empty->moe"))
    if count == 4:
        vote = replies[3]["reply"]
        a = (vote["candidate"] == "A") != reverse
        check(vote["candidate"] in ("A", "B"))
        check(result.adjudication.verdict == ("arbitrate->aao" if a else "arbitrate->moe"))
        check(vote["event_id"] == result.adjudication.candidate.event_id)
    return result


def export(tasks, log, out, reverse):
    check(set(log) <= set(tasks))
    out.mkdir(parents=True, exist_ok=False)
    for i, (key, t) in enumerate(tasks.items(), 1):
        answers = log.get(key, [])
        if reverse and len(answers) != 4:
            continue
        try:
            run_case(t, answers[:3] if reverse else answers, reverse)
        except Pending as ask:
            label = "r" if reverse else "abcd"[len(answers)]
            (out / f"{label}{i:02d}.txt").write_text(ask.prompt, encoding="utf8", newline="\n")
        else:
            check(not reverse)


def predictions(tasks, log):
    check(log.keys() == tasks.keys())
    paths = {}
    for key, t in tasks.items():
        answers = log[key]
        check(type(answers) is list and len(answers) in (3, 5))
        check(all(type(a) is dict for a in answers))
        full = run_case(t, answers[:4])
        alt = run_case(t, answers[:3] + answers[4:], True) if len(answers) == 5 else full
        paths[key] = {
            "full": full.global_read,
            "window": full.structure_probe.candidate,
            "original": full.adjudication.candidate,
            "reversed": alt.adjudication.candidate,
            "kept": list(full.structure_probe.final_window),
        }
    return paths


def score(data, tasks, log):
    guesses = predictions(tasks, log)
    gold = {}
    rows = []
    for key, name in zip(tasks, select(data), strict=True):
        ref = json.loads(data[name])
        step = int(ref["mistake_step"])
        check(0 <= step < len(tasks[key]["events"]))
        gold[key] = {"mistake_step": step, "mistake_agent": ref["mistake_agent"]}
        pred = guesses[key]
        rows.append(
            {
                "case": key,
                "gold": step,
                "gold_in_window": step in pred["kept"],
                **{k: pred[k].step_index for k in ("full", "window", "original", "reversed")},
            }
        )

    def named(items):
        return {"Algorithm-Generated/" + k: v for k, v in items.items()}

    metrics = {}
    for method in ("full", "window", "original", "reversed"):
        picked = {
            k: (p[method].agent_name, p[method].step_index) if p[method].step_index is not None else None
            for k, p in guesses.items()
        }
        metrics[method] = base.evaluate(named(tasks), named(gold), named(picked))["all"]
        metrics[method].update(changes(rows, method))
    return {
        "metrics": metrics,
        "keys": base.KEYS,
        "rows": rows,
        "omitted": sum(not r["gold_in_window"] for r in rows),
        "oracle": sum(r["gold"] in (r["full"], r["window"]) for r in rows),
        "disagree": sum(r["full"] != r["window"] for r in rows),
        "sensitive": sum(r["original"] != r["reversed"] for r in rows),
        "resolved_id": sum(
            v["window"].event_id != log[k][2]["reply"]["event_id"] for k, v in guesses.items()
        ),
    }


def changes(rows, method):
    return {
        "gained": sum(r["full"] != r["gold"] == r[method] for r in rows),
        "lost": sum(r["full"] == r["gold"] != r[method] for r in rows),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("data", type=Path)
    parser.add_argument("--deps", type=Path, required=True)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--reverse", action="store_true")
    args = parser.parse_args()
    if not sys.flags.isolated:
        parser.error("use python -B -I -S")
    sys.addaudithook(base.offline)
    sys.path.append(str(args.deps.resolve(strict=True)))
    code = base.pinned(args.source, True)
    data = base.pinned(args.data, False)
    tasks = prepare(data)
    with tempfile.TemporaryDirectory() as tmp:
        for name, body in code.items():
            dst = Path(tmp) / name
            dst.parent.mkdir(exist_ok=True, parents=True)
            dst.write_bytes(body)
        sys.path.insert(0, tmp)
        if args.out:
            export(tasks, parse_object(args.log.read_bytes()) if args.log else {}, args.out, args.reverse)
        else:
            print(json.dumps(score(data, tasks, parse_object((args.log or FROZEN).read_bytes())), indent=2))


if __name__ == "__main__":
    main()
