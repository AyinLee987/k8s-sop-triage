"""Read-only check of archived V4 attribution reviews against the public coordinates."""

import argparse
import hashlib
from collections import Counter
from pathlib import Path

from scripts import history_first as first
from scripts import history_first_score as score
from scripts import history_specific as specific
from scripts import history_specific_score as specific_score
from scripts import history_transfer as transfer
from scripts import history_transfer_score as transfer_score

h, require = first.h, first.require
# These digests bind the job order to the actual worker inputs, not the reference labels.
LOCKS = {
    191: "4303e61ccb8e7717d89b46a00517c55b0e0f034251f585f7abdbbfdf3d33a2cc",
    192: "ec0904a17c9e33008bec95ffd8d7e4bd6ca52e3e6aa7a106f08a650cb374fe02",
    196: "e8b486b5ee21ba9c064eecee851103060f8a5047efa79785f354b479b152bada",
}


def recover(folder, task, paper, arm, prompt):
    """Regenerate only directly observable marks. Do not infer a semantic label."""
    ins = h.get(folder / "input.json")
    require(ins == {"prompt": prompt, "model": h.EDITOR, "effort": "high"})
    require(h.get(folder / "schema.json") == task.SHAPE)
    status = h.get(folder / "exit.json")
    require(status["args"] == h.digest(h.arguments(folder, h.EDITOR, False)))
    raw = (folder / "events.jsonl").read_bytes()
    row = {
        "sha": hashlib.sha256(raw).hexdigest(),
        "status": status["status"],
        "time": status["elapsed"],
        "marks": None,
        "usage": None,
        "issue": "exit",
    }
    if status["status"] != 0:
        return row
    try:
        row["issue"] = "events"
        decoded = h.decode(raw, folder, False)
        u = decoded["usage"]
        row["usage"] = [
            u["input_tokens"],
            u["output_tokens"],
            u.get("cached_input_tokens", 0),
        ]
        row["issue"] = "content"
        row["marks"] = task.inspect(paper, arm, decoded["result"])
        row["issue"] = ""
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    return row


def verify_record(receipt, record):
    require(receipt["issue"] == record["issue"] and receipt["usage"] == record["usage"])
    observed = [a[:3] for a in record["alerts"]]
    if receipt["issue"]:
        require(receipt["marks"] is None and not observed)
    else:
        require(observed == receipt["marks"])


def verify(lab, runs, round_id, public=score.ROOT):
    require(round_id in LOCKS and h.EDITOR == "gpt-6.3-astra")
    if round_id == 191:
        task, ledger = first, "HISTORY_FIRST.json"
    elif round_id == 192:
        task, ledger = specific, "HISTORY_SPECIFIC.json"
    else:
        task, ledger = transfer, "HOLMES_TRANSFER.json"
    data = h.get(public / ledger)
    runs = runs.resolve()
    jobs = task.design()
    papers = task.archive(lab.resolve())
    prompts = {k: task.prompt(papers[s], a) for k, (s, a, _) in jobs.items()}
    require(h.digest([jobs, prompts]) == LOCKS[round_id])
    require(
        h.get(runs / "freeze.json")
        == {
            "sign": LOCKS[round_id],
            "shape": h.digest(task.SHAPE),
            "model": h.EDITOR,
            "effort": "high",
        }
    )
    audit = h.get(runs / "summary.json")
    require(data.keys() == jobs.keys() == audit.keys())
    if round_id == 191:
        score.summarize(data, public)
        require(
            h.get(runs / "body.json")
            == {k: audit[k] for k, v in jobs.items() if v[1] == "body"}
        )
    elif round_id == 192:
        specific_score.summarize(data, public)
    else:
        transfer_score.summarize(data, public)
        observed = {
            (s, i)
            for s, p in papers.items()
            for i, row in enumerate(p["list"], 1)
            if row["role"] == "secondary"
        }
        require(observed == transfer_score.reference(public).keys())
    issues = Counter()
    positions = 0
    for key, (slot, arm, _) in jobs.items():
        actual = recover(runs / key, task, papers[slot], arm, prompts[key])
        require(actual == audit[key])
        verify_record(actual, data[key])
        positions += sum(mark[2] is not None for mark in actual["marks"] or [])
        issues[actual["issue"] or "valid"] += 1
    return {
        "round": round_id,
        "attempts": len(jobs),
        "receipts": dict(issues),
        "quotes": positions,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round", type=int, choices=sorted(LOCKS), required=True)
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    args = parser.parse_args()
    try:
        outcome = verify(args.lab, args.runs, args.round)
    except (ValueError, KeyError, TypeError, OSError, AttributeError):
        parser.error("archive, runner path or public ledger mismatch")
    print(h.encode(outcome))


if __name__ == "__main__":
    main()
