"""Local grader for the cart mini-suite. A joint hit requires valid references, not keywords."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from types import SimpleNamespace

from .lab import CASES, _verify
from .upstream import REVISION


def read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 512_000:
        raise ValueError("expected a small regular JSON file")
    return json.loads(path.read_bytes())


def witnesses(task):
    """Require the read-back and an event discriminating the proposed mechanism.

    Missing-call evidence only makes sense for this lab's complete per-order capture.
    A successful EmptyCart with residual lines cannot distinguish stale reads from lost writes.
    """
    rpc = task["rpc"]
    if (
        not rpc
        or any(type(e.get("event")) is not int for e in rpc)
        or [e["event"] for e in rpc] != list(range(1, len(rpc) + 1))
    ):
        raise ValueError("broken event references")
    before, after = rpc[0], rpc[-1]
    if (
        before["method"] != "cartservice.GetCart"
        or after["method"] != before["method"]
        or after.get("session") != before["session"]
        or after["status"] != "OK"
    ):
        raise ValueError("missing same-session readback")
    clears = [e for e in rpc if e["method"] == "cartservice.EmptyCart"]
    charges = [e for e in rpc if e["method"] == "paymentservice.Charge" and e["status"] == "OK"]
    if len(charges) != 1 or len(clears) > 1:
        raise ValueError("ambiguous transaction")
    key = clears[0] if clears else charges[0]
    return {key["event"], after["event"]}


def grade_one(task, truth, reply):
    """Score localization, mechanism and evidence separately, then take their conjunction."""
    refs = witnesses(task)
    # Recheck that an answer key still matches the observed trace; e.g., detect swapped task files.
    checks = task["checks"]
    probe = SimpleNamespace(
        stage="done",
        reason="",
        http_status=200,
        checks=checks,
        status="ok" if checks.get("cart_cleared") == "pass" else "violation",
    )
    _verify(truth["case"], probe, task["rpc"])
    miss = {"valid": False, "object": False, "mechanism": False, "evidence": False, "joint": False}
    if not isinstance(reply, dict) or set(reply) != {"object", "mechanism", "events", "limitations"}:
        return miss
    events = reply["events"]
    if (
        not isinstance(events, list)
        or any(type(i) is not int or not 1 <= i <= len(task["rpc"]) for i in events)
        or len(events) != len(set(events))
        or reply["object"] not in (None, "checkoutservice", "cartservice")
        or not isinstance(reply["mechanism"], str)
        or not isinstance(reply["limitations"], str)
        or reply["mechanism"] not in {a["mechanism"] for a in CASES.values()} | {"unknown"}
        or not reply["limitations"].strip()
    ):
        return miss
    obj = reply["object"] == truth["object"]
    mechanism = reply["mechanism"] == truth["mechanism"]
    # Blanket citation of every event is not sufficient evidence selection.
    evidence = refs.issubset(events) and len(events) < len(task["rpc"])
    return {
        "valid": True,
        "object": obj,
        "mechanism": mechanism,
        "evidence": evidence,
        "joint": obj and mechanism and evidence,
    }


def score(batch: Path, replies: Path):
    key = read(batch / "private" / "answers.json")
    answers = key["answers"]
    if (
        key["upstream"] != REVISION
        or len(answers) != len(CASES)
        or {v["case"] for v in answers.values()} != set(CASES)
    ):
        raise ValueError("expected a complete verified cart suite")
    if any(not re.fullmatch("[a-f0-9]{24}", name) for name in answers):
        raise ValueError("invalid task id")
    if any(p.name not in {f"{name}.json" for name in answers} for p in replies.iterdir()):
        raise ValueError("unexpected reply file")
    results = {}
    for name, truth in answers.items():
        if truth != {"case": truth["case"], **CASES[truth["case"]]}:
            raise ValueError("answer key incompatible with this suite")
        task = read(batch / "tasks" / name / "task.json")
        path = replies / f"{name}.json"
        reply = None
        if path.exists():
            try:
                reply = read(path)
            except (ValueError, RecursionError):
                pass
        results[name] = {"case": truth["case"], "missing": not path.exists(), **grade_one(task, truth, reply)}
    summary = {
        k: sum(v[k] for v in results.values())
        for k in ("missing", "valid", "object", "mechanism", "evidence", "joint")
    }
    return {"total": len(results), **summary, "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("replies", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = score(args.batch, args.replies)
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps({k: v for k, v in result.items() if k != "results"}))


if __name__ == "__main__":
    main()
