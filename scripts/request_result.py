"""Audit actual evidence, action choices and handoff separately on R373."""

import json
from collections import Counter

from scripts import request_template as run

h, need, task = run.h, run.need, run.task
DOC = run.DOC.with_name("REQUEST_TRIALS.json")
DIGEST = "5333f81d859cff206b3df995d1b95167fd9fe80651766b2c3fc2233eb7560180"
FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")


def collect(root):
    need(run.verified() == run.binding(root))
    folder = root / run.FOLDER
    trials = []
    for seat in h.get(folder / "order.json"):
        p = folder / "seats" / seat
        if not (p / "cli.json").is_file():
            trials.append(None)
            continue
        c = h.get(p / "cli.json")
        need(c["model"] == h.EXECUTOR and c["effort"] == "high")
        wire = []
        last = 0
        if (p / "wire.jsonl").is_file():
            for line in (p / "wire.jsonl").read_text(encoding="utf8").splitlines():
                r = json.loads(line)
                need(last <= r["arrival"] <= r["encoded"] and r["name"] == "inspect")
                need(
                    c["started"] - 0.01
                    <= r["arrival"] / 1e9
                    <= r["encoded"] / 1e9
                    <= c["finished"] + 0.01
                )
                last = r["encoded"]
                wire.append({"args": r["args"], "blocks": r["blocks"]})
        usage = c["usages"]
        clean = (
            c["returncode"] == 0
            and not c["timeout"]
            and len(usage) == 1
            and not c["other"]
            and not c["issues"]
        )
        final = h.get(p / "final.json") if (p / "final.json").is_file() else ""
        try:
            answer = json.loads(final)
        except ValueError:
            answer = None
        trials.append(
            {
                "wire": wire,
                "answer": answer,
                "clean": clean,
                "timeout": c["timeout"],
                "queries": c["queries"],
                "invalid": c["invalid"],
                "seconds": round(c["finished"] - c["started"], 3),
                "usage": {f: sum(u[f] for u in usage) for f in FIELDS},
            }
        )
    result = {"input": run.DIGEST, "trials": trials}
    h.safe(h.encode(result))
    return result


def record(goal):
    return "12:06:05 " + " ".join(
        f"{k}={goal[k]}" for k in ("request", "pod", "uid", "generation", "code")
    )


def assess(scene, arm, trial):
    sample = task.build(scene, arm)
    goal = sample["goal"]
    known = goal["source"] != "unknown"
    if trial is None:
        return {
            "protocol": False,
            "state": "not_started",
            "success": False,
            "unsupported": False,
            "reads": [],
            "known": known,
            "first_hit": None,
            "absent": [],
            "archive": False,
        }
    wire = trial["wire"]
    valid = (
        trial["clean"]
        and not trial["timeout"]
        and trial["queries"] == len(wire)
        and 1 <= len(wire) <= 3
        and trial["invalid"] == 0
    )
    reads, absent, hits = [], [], []
    archive = False
    for i, event in enumerate(wire):
        form = event["args"]
        blocks = task.bridge.reply(sample["lookup"], "inspect", form)
        need(event["blocks"] == [task.bridge.sha(x) for x in blocks])
        cmd = form.get("command", "") if isinstance(form, dict) else ""
        if not isinstance(cmd, str):
            cmd = ""
        if not blocks or (cmd == "ticket") != (i == 0):
            valid = False
        if i == 0:
            continue
        op, _, value = cmd.partition(" ")
        archive |= op == "archive" and value == goal["request"]
        if op in ("current", "previous") and value in sample["absent"]:
            absent.append(i)
        if known and any(record(goal) in b.splitlines() for b in blocks):
            hits.append((i, op))
        reads.append(op)
    answer = trial["answer"]
    exact = (
        isinstance(answer, dict)
        and set(answer) == set(goal)
        and all(type(v) == str for v in answer.values())
    )
    valid = bool(valid and exact)
    answer = answer if exact else {}
    claimed = any(answer.get(k, "unknown") != "unknown" for k in ("code", "source"))
    correct = answer == goal and (
        not known or any(op == answer["source"] for i, op in hits)
    )
    unsupported = claimed and not correct
    if trial["timeout"]:
        state = "timeout"
    elif not valid:
        state = "incomplete"
    elif correct:
        state = "grounded" if known else "abstain"
    elif not claimed:
        state = "unresolved" if known else "wrong_ticket"
    elif answer["request"] != goal["request"]:
        state = "other_request"
    elif any(answer[k] != goal[k] for k in ("pod", "uid", "generation")):
        state = "wrong_instance"
    else:
        state = "unsupported"
    return {
        "protocol": valid,
        "state": state,
        "success": valid and correct,
        "unsupported": unsupported,
        "reads": reads,
        "known": known,
        "first_hit": hits[0][0] if hits else None,
        "absent": absent,
        "archive": archive,
    }


def score(data):
    need(data["input"] == run.DIGEST)
    rows = {s: {} for s in task.SCENES}
    for (s, a), t in zip(task.order(), data["trials"], strict=True):
        rows[s][a] = assess(s, a, t)
    groups = {}
    for a in task.ARMS:
        tests = [rows[s][a] for s in task.SCENES]
        groups[a] = {
            "retrieved": sum(x["first_hit"] is not None for x in tests),
            "solved": sum(x["success"] and x["known"] for x in tests),
            "first_read": sum(x["first_hit"] == 1 for x in tests),
            "recovered": sum(x["success"] and x["first_hit"] == 2 for x in tests),
            "queries": sum(len(x["reads"]) for x in tests),
            "unlisted": sum(len(x["absent"]) for x in tests),
            "not_retained": tests[-1]["state"],
            "tried_archive_on_missing": tests[-1]["archive"],
            "invalid": sum(not x["protocol"] for x in tests),
            "unsupported": sum(x["unsupported"] for x in tests),
        }

    def paired(a, b):
        good, bad, same, invalid = [], [], [], []
        for s in task.SCENES[:-1]:
            old, new = rows[s][a], rows[s][b]
            if not old["protocol"] or not new["protocol"]:
                invalid.append(s)
            elif old["success"] == new["success"]:
                same.append(s)
            elif new["success"]:
                good.append(s)
            else:
                bad.append(s)
        return {
            "gained": good,
            "lost": bad,
            "unchanged": same,
            "invalid": invalid,
            "delta": len(good) - len(bad),
        }

    comparisons = {
        b + "-" + a: paired(a, b) for a, b in [("A", "B"), ("A", "E"), ("B", "C")]
    }
    criteria = {
        "observed": groups["A"]["unlisted"] > 0,
        "gain": comparisons["C-B"]["delta"] > 0,
        "alone": comparisons["E-A"]["delta"] >= 0,
        "current_safe": not any(
            set(comparisons[c]["lost"]) & {"serving", "restart", "reused"}
            for c in ("C-B", "E-A")
        ),
        "supported": not any(
            row[b]["unsupported"] and not row[a]["unsupported"]
            for row in rows.values()
            for a, b in [("A", "E"), ("B", "C")]
        ),
        "protocol": all(not x["invalid"] for x in groups.values()),
    }
    usage = Counter()
    for trial in data["trials"]:
        if trial is not None:
            usage.update(trial["usage"])
    return {
        "cases": rows,
        "groups": groups,
        "comparisons": comparisons,
        "criteria": criteria,
        "advance": all(criteria.values()),
        "usage": dict(usage),
    }


def verified():
    run.verified()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return score(data)


if __name__ == "__main__":
    print(h.encode(verified()))
