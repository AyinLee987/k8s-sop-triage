"""R172. Keep three auditable drafts even when the final review does not arrive."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from scripts import checkout_phase_outcomes as score
from triage import shift_receipt

task = score.task
require = task.require
h = score.h
FILE = score.FILE.with_name("CHECKOUT_PHASE_DRAFTS.json")


def receipts(cases, cell, folder):
    replies = h.get(folder / "replies.json")
    phrase, want = task.request(cases, cell, [v["ticket"] for v in replies])
    require(replies == want)
    require(
        h.get(folder / "input.json")
        == {"prompt": phrase, "model": h.EXECUTOR, "effort": "high"}
    )
    events = (
        json.loads(l)
        for l in (folder / "events.jsonl").read_text(encoding="utf8").splitlines()
    )
    calls = [
        e["item"]
        for e in events
        if e["type"] == "item.completed" and e["item"]["type"] == "mcp_tool_call"
    ]
    notes = []
    for i, (call, r) in enumerate(zip(calls, replies, strict=True), 1):
        x = h.get(folder / f"{i}.json")
        a = x["arguments"]
        require(shift_receipt.validate(a, r["ticket"], i) and a == call["arguments"])
        require(x == {"issued": i, "ok": True, "arguments": a, "text": r["text"]})
        require(call["result"]["content"] == [{"type": "text", "text": r["text"]}])
        notes.append(a["note"])
    return {"response": {"notes": notes}}


def export(cases, folder, seal):
    records = {k: receipts(cases, c, folder / k) for k, c in task.design(cases).items()}
    manifest, rows = score.drafts(cases, records, seal)
    return {"seals": manifest, "rows": rows}


def verify(cases, packet, votes):
    require(
        packet.keys() == {"seals", "rows"}
        and packet["rows"].keys() == task.design(cases).keys()
    )
    score.analyze(cases, votes)
    seals = packet["seals"]
    require(
        seals.keys() == votes["seals"].keys()
        and all(re.fullmatch("[0-9a-f]{64}", s) for s in seals.values())
    )
    grouped = {arm: [] for arm in task.ARMS}
    missing = []
    for card in votes["sessions"]:
        key = card["slot"]
        grade = packet["rows"][key]
        require(
            grade.keys()
            == {
                "expected",
                "verdicts",
                "plans",
                "states",
                "opposite_final",
                "first_error",
                "changed_without_evidence",
            }
        )
        if card["result"] is not None:
            result = card["result"]
            require(
                all(
                    h.encode(result[name]) == h.encode(value)
                    for name, value in grade.items()
                )
            )
        else:
            missing.append(key)
            cell = task.design(cases)[key]
            score.verify(
                cases,
                cell,
                dict(
                    **grade,
                    final="invalid",
                    final_plan="invalid",
                    self_reports=0,
                    anchored=[],
                    correct_final=False,
                    peer=task.direction(cases[cell[0]], "peer"),
                ),
            )
        grouped[card["arm"]].append(grade)
    if not missing:
        require(seals == votes["seals"])
    totals = {}
    for arm, group in grouped.items():
        totals[arm] = {
            "sessions": len(group),
            "correct": [
                sum(r["states"][i] == "correct" for r in group) for i in range(3)
            ],
            "first_errors": sum(r["first_error"] is not None for r in group),
            "plan_changes": [
                sum(r["plans"][i] != r["plans"][i + 1] for r in group) for i in range(2)
            ],
            "changes_after_history": sum(
                r["verdicts"][0] == "open"
                and r["verdicts"][1] in score.PHASES
                and r["states"][:2] == ["correct", "correct"]
                for r in group
            ),
        }
    return {"without_verified_final": missing, "stages": totals}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--verify-private", type=Path, nargs=2)
    args = p.parse_args()
    cases = task.examples(task.archives())
    packet = h.get(FILE)
    if args.verify_private:
        require(h.encode(export(cases, *args.verify_private)) == h.encode(packet))
    print(h.encode(verify(cases, packet, h.get(score.FILE))))


if __name__ == "__main__":
    main()
