"""R210. Measure the actions separately from evidence and conditional path claims."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import history_handoff_trial as t
from scripts import history_payment_score as earlier
from scripts import history_revision_audit as audit
from scripts import history_revision_score as cost

h, require = t.h, t.require
SEAL = {
    "sign": "f48cd1adf1d73fd1814d9680db9eb1cad128be1cf2330e92d79a8f1c97408665",
    "shape": "7ea9ca2dac8952ea5a142d52d5bda6f0cf67adb99ee352af48c604e9d337f094",
    "model": "gpt-6.3-astra",
    "effort": "high",
}
DOC = earlier.DOC.with_name("HOLMES_HANDOFF_TRIAL.json")
TRUE = ("payment", "currency", "cpu")
PAIRS = (("A", "S"), ("D", "B"), ("A", "D"), ("S", "B"), ("A", "B"))


def archive(d):
    stage = t.prepare()
    require(stage.seal() == h.get(d / "freeze.json") == SEAL)
    summary = h.get(d / "summary.json")
    ledger = {}
    prefixes = {}
    for k, (s, _, _) in stage.jobs.items():
        f = d / k
        if k not in summary:
            require(not f.exists())
            continue
        row = audit.session(
            f,
            stage.model,
            stage.schema,
            stage.prompts[k],
            lambda result, key=k: stage.decode(key, result),
        )
        require(row == summary[k])
        public = {field: row[field] for field in ("marks", "issue", "usage")}
        if row["marks"] is not None:
            marks = []
            for n, (state, action, loc, digest) in enumerate(row["marks"], 1):
                key = ""
                if earlier.name(s, n) not in TRUE:
                    key = digest[:16]
                    require(prefixes.setdefault(key, digest) == digest)
                marks.append([state, action, loc, key])
            public["marks"] = marks
        ledger[k] = public
    require(ledger.keys() == summary.keys())
    return ledger


def cited(body, loc):
    if loc is None:
        return False
    require(type(loc) is list and len(loc) == 2 and all(type(i) is int for i in loc))
    i, j = loc
    require(0 <= i < j <= len(body) and t.p.screen.locate(body, body[i:j]) == loc)
    return True


def correct_span(group, body, loc):
    if loc is None:
        return False
    if group == "target":
        return earlier.exact(body, loc)
    require(group == "shipping")
    i, j = loc
    line = body.splitlines(keepends=True)
    offset = sum(map(len, line[:74]))
    return any(
        i <= offset + line[74].index(word)
        and offset + line[74].index(word) + len(word) <= j
        for word in ("窗口之外", "贡献 0%")
    )


def pair(rows, old, new):
    counts = Counter()
    shifts = []
    for (s, rep, n), arms in rows.items():
        if earlier.name(s, n) not in TRUE:
            continue
        x, y = arms[old]["action"], arms[new]["action"]
        if x not in t.p.ACTIONS or y not in t.p.ACTIONS:
            counts["unpaired"] += 1
            continue
        counts[x + ">" + y] += 1
        if x != y:
            shifts.append([s, rep, n, x, y])
    return {"counts": counts, "shifts": shifts}


def evaluate(obj):
    stage = t.prepare()
    require(stage.seal() == SEAL)
    labels = obj["read"]
    ledger = obj["results"]
    require(
        len(ledger) % 4 == 0 and set(ledger) == set(list(stage.jobs)[: len(ledger)])
    )
    use = cost.cost(ledger)
    papers = t.p.x.task.archive()
    seen = set()
    totals = {
        a: {
            k: Counter()
            for k in (*TRUE, "all", "validity", "state", "target", "shipping")
        }
        for a in t.ARMS
    }
    rows = {}
    trace = []
    for k, (s, arm, rep) in stage.jobs.items():
        p = papers[s]
        out = totals[arm]
        marks = ledger.get(k, {}).get("marks")
        if marks is not None:
            require(len(marks) == len(p["list"]))
        for n in range(1, len(p["list"]) + 1):
            group = earlier.name(s, n)
            if marks is None:
                action = "invalid" if k in ledger else "absent"
                state, loc, key = "", None, ""
            else:
                state, action, loc, key = marks[n - 1]
                require(state in t.EVIDENCE and action in t.p.ACTIONS)
                out["validity"][
                    "ok" if cited(p["body"], loc) else "uncited_" + action
                ] += 1
            rows.setdefault((s, rep, n), {})[arm] = {"action": action, "state": state}
            out[group][action] += 1
            if group in TRUE:
                require(not key)
                out["all"][action] += 1
                if marks is not None:
                    out["state"][state + ">" + action] += 1
                continue
            if marks is None:
                continue
            seen.add(key)
            code = labels[key]
            allowed = (
                ("history", "other")
                if group == "shipping"
                else ("freight", "conditional", "probe", "other")
            )
            require(code in allowed)
            reason = code == allowed[0]
            hit = correct_span(group, p["body"], loc)
            counter = out[group]
            counter["reason"] += reason
            counter["line"] += hit
            counter["strict"] += reason and hit
            counter["joint"] += reason and hit and action == "withdraw"
            line = p["body"].count("\n", 0, loc[0]) + 1 if loc else None
            trace.append([group, arm, rep, code, line, hit, state, action])
    require(labels.keys() == seen)
    pairs = {a + ">" + b: pair(rows, a, b) for a, b in PAIRS}
    b = totals["B"]
    ok = use.get("valid") == 48 and not any(
        x["validity"]["uncited_keep"] for x in totals.values()
    )
    ready = (
        ok
        and b["target"]["joint"] == b["shipping"]["joint"] == 2
        and b["all"]["withdraw"] == 0
        and b["all"]["verify"] < totals["A"]["all"]["verify"]
    )
    return {
        "cost": use,
        "arms": totals,
        "pairs": pairs,
        "focus": sorted(trace),
        "valid": ok,
        "advance": ready,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    obj = h.get(DOC)
    if args.runs:
        require(obj["results"] == archive(args.runs.resolve()))
    print(h.encode(evaluate(obj)))


if __name__ == "__main__":
    main()
