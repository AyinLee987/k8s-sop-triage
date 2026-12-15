"""Reproducible offline cart controls. Generates synthetic RPC fixtures unless --source is supplied."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import challenge, intervention, lab, repair, timeline

POLICIES = ("reference", "latest", "fixed-key")
DEFAULT_SEED = 20261215


def fixtures():
    """Mirror only the public RPC shapes and page checks accepted by lab._verify."""
    def read(lines):
        return {"method": challenge.READ, "session": 1, "status": "OK", "lines": lines}

    tasks = {}
    for case in lab.CASES:
        rows = [
            read(0),
            {"method": challenge.ADD, "session": 1, "status": "OK"},
            read(1),
            read(1),
            {"method": challenge.CHARGE, "status": "OK"},
        ]
        if case != "B01":
            rows.append({
                "method": challenge.EMPTY, "session": 2 if case == "B02" else 1,
                "status": "FailedPrecondition" if case == "B03" else "OK",
            })
        rows += [{"method": "emailservice.SendOrderConfirmation", "status": "OK"}, read(0 if case == "B00" else 1)]
        checks = {"cart_contents": "pass", "display_total": "pass", "cart_cleared": "pass" if case == "B00" else "fail"}
        tasks[case] = {"prompt": lab.PROMPT, "rpc": lab._evidence(rows), "checks": checks}
    return tasks


def investigate(ticket, policy):
    """Independent control policy. Its only inputs are a ticket and four public tool responses."""
    session = ticket["session"]
    end = ticket["as_of"]
    ledger = (yield {"op": "ledger", "value": session})["matches"]
    charges = sorted((e for e in ledger if e["tick"] <= end), key=lambda e: e["tick"])
    latest = charges[-1]
    paid = next(e for e in reversed(charges) if e["status"] == "OK")
    order = paid["request"]
    trace = (yield {"op": "trace", "value": order})["matches"]
    before, = [e for e in trace if e["method"] == challenge.READ]
    clear = next((e for e in trace if e["method"] == challenge.EMPTY), None)
    activity, = (yield {"op": "activity", "value": session})["matches"]
    changes = [e for e in activity["events"] if paid["tick"] < e["tick"] <= end]
    last = next(e for e in reversed(changes) if e["method"] == challenge.READ)
    needed = "capture" if not clear else "key" if clear["status"] == "OK" else "retries"
    channel = "key" if policy == "fixed-key" else needed
    reports = (yield {"op": channel, "value": clear["id"] if clear else order})["matches"]
    decision = {"op": "submit", "paid": latest["request"] if policy == "latest" else order,
                "latest": latest["request"], "object": None, "mechanism": "insufficient_evidence", "events": []}
    if channel != needed:
        # The deliberately inflexible policy has exhausted the budget. Never obtain a hidden fifth response.
        yield decision
        return

    control, = reports
    evidence = {e["id"] for e in (paid, latest, before, activity, last, control)}
    if clear:
        evidence.add(clear["id"])
    success = None
    if channel == "capture":
        if control["capture"] == "complete":
            decision.update(object="checkoutservice", mechanism="missing_call")
    elif channel == "key":
        if control["session"] != before["session"]:
            decision.update(object="checkoutservice", mechanism="wrong_key")
        else:
            success = clear
    elif not isinstance(control.get("session"), str) or not challenge.ID.fullmatch(control["session"]):
        pass  # Cannot assign responsibility for a retry without the original request parameter.
    elif control["session"] != before["session"]:
        decision.update(object="checkoutservice", mechanism="wrong_key")
    else:
        success = next((r for r in reversed(control["attempts"])
                        if clear["tick"] < r["tick"] <= end and r["status"] == "OK"), None)
        if not success:
            decision.update(object="cartservice", mechanism="failed_write")
    if success:
        empty = next((e for e in changes if e["tick"] > success["tick"] and e.get("lines") == 0), None)
        add = next((e for e in changes if empty and empty["tick"] < e["tick"] < last["tick"]
                    and e["method"] == challenge.ADD and e["status"] == "OK"), None)
        if not last["lines"]:
            decision.update(mechanism="retry_cleared" if channel == "retries" else "healthy")
        elif add:
            decision.update(mechanism="retry_then_readded" if channel == "retries" else "readded")
            evidence.update((empty["id"], add["id"]))
        elif (activity["since"] <= success["tick"]
              and not any(e["method"] == challenge.ADD and e["status"] == "OK"
                          and success["tick"] < e["tick"] < last["tick"] for e in changes)):
            decision.update(object="cartservice", mechanism="ack_without_effect")
    decision["events"] = sorted(evidence)
    yield decision


class _ControlStream(io.StringIO):
    """One JSONL message at a time, through the exact same adapter as timeline play."""

    def __init__(self, policy):
        super().__init__()
        self.policy = policy
        self.agent = None

    def readline(self, size=-1):
        response = json.loads(self.getvalue())
        self.seek(0)
        self.truncate()
        if self.agent is None:
            self.agent = investigate(response, self.policy)
            request = next(self.agent)
        else:
            request = self.agent.send(response)
        return json.dumps(request) + "\n"


def record(batch: Path, attempts: Path, policy: str):
    if policy not in POLICIES:
        raise ValueError("unknown control policy")
    for folder in sorted((batch / "tasks").iterdir()):
        stream = _ControlStream(policy)
        timeline.play(batch, folder.name, attempts, stream, stream)
        if json.loads(stream.getvalue()) != {"received": True}:
            raise RuntimeError("investigation did not submit a decision")


def run(out: Path, seed: int = DEFAULT_SEED, source: Path | None = None):
    out.mkdir(parents=True, exist_ok=False)
    batch = out / "batch"
    if source is None:
        # lab.export assigns random aliases. timeline.build discards those during normalization.
        with TemporaryDirectory(prefix="cart-contract-") as tmp:
            fixture_dir = Path(tmp) / "input"
            lab.export(fixtures(), fixture_dir)
            total = timeline.build(fixture_dir, batch, seed)
    else:
        total = timeline.build(source, batch, seed)

    # Freeze all original runs and interventions before asking the private scorer anything.
    for policy in POLICIES:
        root = out / policy
        original = root / "original"
        record(batch, original, policy)
        for mode in ("closed", "fork"):
            intervention.run(batch, original, root / mode, allow_branch=mode == "fork")

    info = challenge._read(batch / "private" / "answers.json")
    summary = {
        "version": info["version"], "prompt_revision": info["prompt_revision"], "seed": seed,
        "total": total, "query_limit": timeline.LIMIT,
        "source": {"kind": "synthetic_contract" if source is None else "lab_export",
                   "revision": info["revision"], "sha256": info["source_hash"]},
        "policies": {},
    }
    for policy in POLICIES:
        root = out / policy
        original = root / "original"
        before = timeline.score(batch, original)
        repair._write(root / "score.json", before)
        scores = {"original": before["joint"]}
        for mode in ("closed", "fork"):
            branch = root / mode
            comparison = repair.compare(batch, original, branch, scorer=timeline.score)
            after = timeline.score(batch, branch / "attempts")
            if before["valid"] != total or after["valid"] != total:
                raise RuntimeError(f"incomplete {policy}/{mode} replay")
            repair._write(branch / "score.json", after)
            repair._write(branch / "comparison.json", comparison)
            replay = challenge._read(branch / "summary.json")
            scores[mode] = {**comparison, "branch_queries": replay["branch_queries"]}
        summary["policies"][policy] = scores
    repair._write(out / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="new output directory, never overwritten")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--source", type=Path, help="optional complete export from experiments.business.lab verify")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("output directory already exists")
    result = run(args.out, args.seed, args.source)
    print(f"{result['source']['kind']} | {result['total']} offline control tasks | seed {args.seed}")
    print("policy      original  closed  fork  branch queries")
    for policy, scores in result["policies"].items():
        print(f"{policy:11s} {scores['original']:8d} {scores['closed']['joint'][1]:7d}"
              f" {scores['fork']['joint'][1]:5d} {scores['fork']['branch_queries']:15d}")


if __name__ == "__main__":
    main()
