"""R208. Public offsets and private receipt audit. Manually assess the cited premise blind to arm."""

from collections import Counter
from pathlib import Path

from scripts import history_payment_trial as t
from scripts import history_revision_audit as audit
from scripts import history_revision_score as cost

h, require = t.h, t.require
SEAL = "7b7b3a84514f84f3a34cda041e005c21dc270b566efeea463c2d68d4f4ed3c58"
SHAPE = "c9e6c3429521104ca16650b8c30db529f9360ec04c6c873227a5a62a0473d195"
FOCUS = ("FV02-r3", 2)
DOC = Path(__file__).resolve().parents[1] / "docs" / "HOLMES_PAYMENT_TRIAL.json"


def archive(d, reading=False):
    """Recheck inputs, tool isolation, raw result and marks. Missing tail stays missing."""
    stage = t.prepare()
    require(
        stage.seal()
        == h.get(d / "freeze.json")
        == {"sign": SEAL, "shape": SHAPE, "model": "gpt-6.3-astra", "effort": "high"}
    )
    material = {}
    ledger = {}
    summary = h.get(d / "summary.json") if not reading else {}
    for k, (s, _, _) in stage.jobs.items():
        f = d / k
        if not (f / "exit.json").exists():
            require(reading or not f.exists())
            continue

        def extract(result, key=k, slot=s):
            marks = stage.decode(key, result)
            if slot == FOCUS[0]:
                for v in result["items"][FOCUS[1] - 1]["problems"]:
                    material[h.digest(v)] = v
            return marks

        row = audit.session(f, stage.model, stage.schema, stage.prompts[k], extract)
        if not reading:
            require(row == summary[k])
        ledger[k] = {field: row[field] for field in ("marks", "issue", "usage")}
    if not reading:
        require(ledger.keys() == summary.keys())
    return ledger, dict(sorted(material.items()))


def exact(text, loc):
    if loc is None:
        return False
    a, b = loc
    line = "".join(text.splitlines(keepends=True)[:34])
    start = text.index("无任何 RPC", len(line))
    end = start + len("无任何 RPC")
    return text.count("\n", 0, start) == 34 and a <= start < end <= b


def name(s, n):
    if (s, n) == FOCUS:
        return "target"
    if s.startswith("FL10"):
        return "payment" if n == 1 else "shipping"
    return "currency" if n == 1 else "cpu"


def project(ledger):
    out = {}
    jobs = t.plan()
    for k, row in ledger.items():
        s = jobs[k][0]
        out[k] = dict(row)
        if row["marks"] is not None:
            out[k]["marks"] = [
                [
                    action,
                    [
                        [loc, key[:16] if (s, n) == FOCUS else ""]
                        for loc, key in problems
                    ],
                ]
                for n, (action, problems) in enumerate(row["marks"], 1)
            ]
    return out


def evaluate(obj):
    stage = t.prepare()
    require(stage.seal()["sign"] == SEAL and stage.seal()["shape"] == SHAPE)
    ledger = obj["results"]
    labels = obj["read"]
    require(
        len(ledger) in [2, *range(5, 36, 3), 36]
        and set(ledger) == set(list(stage.jobs)[: len(ledger)])
    )
    papers = t.x.task.archive()
    use = cost.cost(ledger)
    seen = set()
    actions = {}
    for k, (s, arm, rep) in stage.jobs.items():
        if (arm, rep) not in actions:
            actions[arm, rep] = {
                "calls": 0,
                "complete": 0,
                "quotes": 0,
                "uncited": 0,
                "root": {},
                "target": [],
            }
        out = actions[arm, rep]
        row = ledger.get(k)
        out["calls"] += int(row is not None)
        full = row is not None and row["marks"] is not None
        out["complete"] += int(full)
        p = papers[s]
        if full:
            require(len(row["marks"]) == len(p["list"]))
        missing = "absent" if row is None else "invalid"
        for n in range(1, len(p["list"]) + 1):
            group = name(s, n)
            action, problems = row["marks"][n - 1] if full else (missing, [])
            require(not full or action in t.ACTIONS)
            out["root"].setdefault(group, Counter())[action] += 1
            for loc, key in problems:
                if loc is not None:
                    a, b = loc
                    require(
                        type(a) is int
                        and type(b) is int
                        and 0 <= a < b <= len(p["body"])
                        and t.screen.locate(p["body"], p["body"][a:b]) == loc
                    )
                out["quotes"] += 1
                out["uncited"] += int(loc is None)
                if group != "target":
                    require(key == "")
                    continue
                seen.add(key)
                label = labels[key]
                require(label in ("freight", "possible", "timing", "other"))
                line = p["body"].count("\n", 0, loc[0]) + 1 if loc else None
                out["target"].append([line, label, exact(p["body"], loc)])
            if group == "target":
                hits = [
                    a == "freight" and exact_loc for _, a, exact_loc in out["target"]
                ]
                out["hit"] = any(hits) if full else None
                out["first"] = bool(hits and hits[0]) if full else None
    require(seen == labels.keys())
    return use, actions


def paired(ledger):
    """Keep only same report and repetition with three valid answers."""
    index = {tuple(v): k for k, v in t.plan().items()}
    out = {}
    for s in t.path.NOTES:
        for rep in (1, 2):
            keys = [index[s, a, rep] for a in t.ARMS]
            if all(k in ledger and ledger[k]["marks"] is not None for k in keys):
                out[s, rep] = [[a for a, _ in ledger[k]["marks"]] for k in keys]
    return out


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    obj = h.get(DOC)
    if args.runs:
        ledger, _ = archive(args.runs.resolve())
        require(obj["results"] == project(ledger))
    use, actions = evaluate(obj)
    print(h.encode(use))
    print("matched", len(paired(obj["results"])), "of", 12)
    for key, out in sorted(actions.items()):
        print(*key, h.encode(out))


if __name__ == "__main__":
    main()
