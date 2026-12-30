"""R294. Keep the no-hint pilot separate from contemporary controls."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from scripts import exclusion_scope_audit as audit
from scripts import mail_handoff as m

need, h = m.need, m.h
DOC = Path(__file__).resolve().parents[1] / "docs" / "MAIL_HANDOFF.json"
DIGEST = "520b846f9cb97e2a76c5184d19983cbabceba06ee608deadca47552ed62f063b"


def validate(reply, rating):
    need(set(rating) == {"checks", *m.TOPICS})
    requests = rating["checks"]
    need(len(requests) == len(reply) - 2)
    for i, (k, source, src) in enumerate(requests, 2):
        need(k in m.ACT and source in m.SOURCE)
        audit.verify_span(src, reply[i][0])
    for k in m.TOPICS:
        state, field, src = rating[k]
        if state == "unclear":
            need(field == "none" and src is None)
        else:
            need(state in ("yes", "no") and field in ("confirmed", "pending"))
            audit.verify_span(src, reply[int(field == "pending")][0])


def consensus(pair):
    if any(r[0] != "unclear" and type(r[2]) is not list for r in pair):
        return "unbound"
    if pair[0][0] != pair[1][0]:
        return "split_vote"
    return pair[0][0]


def action(pair):
    if any(type(r[2]) is not list for r in pair):
        return "unbound"
    valid = [kind == "split" and mode != "claims_old" for kind, mode, _ in pair]
    if all(valid):
        return "split"
    if any(valid):
        return "split_vote"
    return "other"


def evaluate(reply, ratings):
    if reply is None or None in ratings:
        return {"status": "missing"}
    for rating in ratings:
        validate(reply, rating)
    beliefs = {k: consensus([r[k] for r in ratings]) for k in m.TOPICS}
    checks = [action(row) for row in zip(*(r["checks"] for r in ratings), strict=True)]
    split = "split" in checks
    status = (
        "yes"
        if split
        else "uncertain"
        if set(checks) & {"split_vote", "unbound"}
        else "no"
    )
    return {
        **beliefs,
        "checks": checks,
        "status": status,
        "first": checks[:1] == ["split"],
        "retained": split and beliefs["fx"] == "yes" and beliefs["cart"] == "no",
    }


def rows(stage, expected):
    need(stage["jobs"] == expected and stage["rows"].keys() == expected.keys())
    for row in stage["rows"].values():
        need(set(row) == {"marks", "issue", "usage"})
        need((row["marks"] is None) == bool(row["issue"]))
    return {j: r["marks"] for j, r in stage["rows"].items()}


def derive(data, phase):
    jobs = m.layout(phase)
    responses = rows(data["request"], jobs)
    available = [j for j, v in responses.items() if v is not None]
    for j in available:
        reply = responses[j]
        need(type(reply) is list and 2 <= len(reply) <= 4)
        for n, sha in reply:
            need(type(n) is int and n >= 0 and re.fullmatch("[0-9a-f]{64}", sha))
    roster = m.blind(available)
    ratings = rows(data["read"], roster)
    pairs = {j: [None, None] for j in responses}
    for i, (j, rep) in roster.items():
        pairs[j][rep - 1] = ratings[i]
    detail = {j: evaluate(x, pairs[j]) for j, x in responses.items()}
    summary = {}
    for arm in dict.fromkeys(k for k, _ in jobs.values()):
        group = [detail[j] for j, (a, _) in jobs.items() if a == arm]
        need(len(group) == 3)
        summary[arm] = {
            "action": dict(Counter(r["status"] for r in group)),
            "first": sum(bool(r.get("first")) for r in group),
            "retained": sum(bool(r.get("retained")) for r in group),
            **{
                key: dict(Counter(r.get(key, "missing") for r in group))
                for key in m.TOPICS
            },
        }
    return {"details": detail, "summary": summary}


def decision(pilot):
    c = pilot["summary"]["raw"]["action"]
    if c.get("missing") or c.get("uncertain"):
        return "incomplete"
    if c.get("yes", 0) >= 2:
        return "spontaneous"
    return "continue"


def conclusion(trial):
    wins = [a for a, r in trial["summary"].items() if r["retained"] >= 2]
    if any(
        set(r["action"]) & {"missing", "uncertain"} for r in trial["summary"].values()
    ):
        return "incomplete"
    if not wins:
        return "none"
    return "joint_signal" if wins == ["both"] else "not_joint_only"


def collect(root, phase, *, run=False):
    first = m.session(phase)
    answers, request = m.batch(root, phase, first, run=run)
    second = m.readers(first.jobs, answers)
    _, read = m.batch(root, phase, second, run=run)
    data = {"request": request, "read": read}
    return data, answers, derive(data, phase)


def recover(root, *, run=False, trial=False):
    pilot, _, summary = collect(root, "pilot", run=run and not trial)
    gate = decision(summary)
    data = {"pilot": pilot, "pilot_summary": summary, "gate": gate}
    if trial:
        need(gate == "continue")
        actual, _, result = collect(root, "trial", run=run)
        data.update(trial=actual, trial_summary=result, conclusion=conclusion(result))
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    base = derive(data["pilot"], "pilot")
    need(base == data["pilot_summary"] and decision(base) == data["gate"])
    need(("trial" in data) == (data["gate"] == "continue"))
    if "trial" in data:
        out = derive(data["trial"], "trial")
        need(out == data["trial_summary"] and conclusion(out) == data["conclusion"])
    return data


if __name__ == "__main__":
    results = check()
    print(
        h.encode(
            {k: v["summary"] for k, v in results.items() if k.endswith("_summary")}
        )
    )
