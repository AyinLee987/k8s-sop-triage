"""R340. Reapply a reporter-side dispatch veto and measure its support on RE2 and RE3."""

from fractions import Fraction

from scripts import dispatch_archive as archive
from scripts import rpc_result as rpc
from scripts import target_picks as picks
from scripts import veto_logs
from scripts.target_cost import ARMS as PRIOR_ARMS

need, h = rpc.need, rpc.h
DOC = rpc.DOC.with_name("VETO_RESULTS.json")
DIGEST = "d691485b4593b35de3969719298a90362015006cd4d1443d782683f5746d5478"
RULES = ("keep", "emitter", "error", "both", "equal")


def selected(name, reporter, chosen, errors, hits):
    need(name in RULES)
    if name == "keep" or reporter != chosen:
        return False
    if name == "emitter":
        return True
    if not errors:
        return False
    if name == "error":
        return True
    return bool(hits and (name == "both" or errors == hits))


def log_hits(row, name):
    pair = row["services"].get(name)
    if pair is None or pair[1][0] == 0:
        return None
    n, count = pair[1]
    need(type(n) is int and type(count) is int and 0 <= count <= n)
    return count


def controls(k, rows, logs):
    row = rows[k]
    name = row["emitter"]
    actual = log_hits(logs[k], name)
    # Missing observations are not zero. Counterfactual donors must have the same
    # service in the post window but it need not lead their own trace table.
    others = [
        n
        for other, ledger in logs.items()
        if other != k and (n := log_hits(ledger, name)) is not None
    ]
    result = {"hits": actual, "donors": len(others), "random": {}}
    for rule in ("both", "equal"):
        if actual is None or not others:
            result["random"][rule] = None
        else:
            num = sum(selected(rule, name, name, row["errors"], n) for n in others)
            result["random"][rule] = [num, len(others)]
    return result


def score_rule(rule, rows, obs):
    caught = []
    blocked = []
    oracle = []
    arms = {}
    matched = {
        name: Fraction()
        for name in ("blocked", "blocked_cases", "caught", "caught_cases", "oracle")
    }
    skipped = []
    for k, x in sorted(rows.items()):
        e = x["emitter"]
        n = x["errors"]
        target = x["truth"]
        trigger = selected(rule, e, e, n, obs[k]["hits"])
        correct = e == target
        if trigger and correct:
            oracle.append(k)
        eligible = 0
        for a, (svc, send) in x["answers"].items():
            counter = arms.setdefault(
                a, {"send": 0, "right": 0, "blocked": 0, "caught": 0}
            )
            if not send:
                continue
            counter["send"] += 1
            counter["right"] += int(svc == target)
            if svc != e:
                continue
            eligible += 1
            if trigger:
                (blocked if correct else caught).append(k + a)
                counter["blocked" if correct else "caught"] += 1
        if rule not in ("both", "equal"):
            continue
        odds = obs[k]["random"][rule]
        if odds is None:
            skipped.append(k)
            continue
        chance = Fraction(*odds)
        if correct:
            matched["oracle"] += chance
        if eligible:
            group = "blocked" if correct else "caught"
            matched[group] += eligible * chance
            matched[group + "_cases"] += chance
    return {
        "arms": arms,
        "caught": len(caught),
        "blocked": len(blocked),
        "caught_keys": caught,
        "blocked_keys": blocked,
        "caught_cases": sorted({k[:4] for k in caught}),
        "blocked_cases": sorted({k[:4] for k in blocked}),
        "oracle": oracle,
        "random": {name: float(z) for name, z in matched.items()}
        if rule in ("both", "equal")
        else None,
        "skipped": skipped,
    }


def evaluate(rows, logs):
    need(rows and rows.keys() == logs.keys())
    for k, x in rows.items():
        need(len(k) == 4 and x["answers"] and x["emitter"] and x["truth"])
        need(x["errors"] is None or type(x["errors"]) is int and x["errors"] >= 0)
        need(
            all(
                type(s) is str and s and type(sent) is bool
                for s, sent in x["answers"].values()
            )
        )
    obs = {k: controls(k, rows, logs) for k in sorted(rows)}
    flags = {
        k: {"emitter": v["emitter"], "errors": v["errors"], **obs[k]}
        for k, v in sorted(rows.items())
    }
    return {
        "observations": flags,
        "positive": [k for k, x in flags.items() if x["errors"]],
        "missing_trace": [k for k, x in flags.items() if x["errors"] is None],
        "missing_log": [k for k, x in flags.items() if x["hits"] is None],
        "zero_log": [k for k, x in flags.items() if x["hits"] == 0],
        "rules": {rule: score_rule(rule, rows, obs) for rule in RULES},
    }


def re2():
    choices = picks.verified()
    drafts = archive.verified()["rows"]
    labels = archive.truth()
    pages = picks.t.q.inputs()
    need(choices.keys() == drafts.keys() == labels.keys() == pages.keys())
    rows = {}
    for k, page in sorted(pages.items()):
        head = page["trace"][0]
        need(choices[k]["choices"]["emitter"] == head["service"])
        rows[k] = {
            "emitter": head["service"],
            "errors": (head["after"] or {}).get("errors"),
            "truth": labels[k]["service"],
            "answers": {
                arm: (drafts[k][arm]["service"], drafts[k][arm]["dispatch"] == "send")
                for arm in PRIOR_ARMS
            },
        }
    need(any(r["emitter"] == r["truth"] and r["errors"] for r in rows.values()))
    return rows


def re3():
    doc = h.get(rpc.DOC)
    need(h.digest(doc) == rpc.DIGEST)
    drafts, labels, _ = rpc.stitch(doc["last"])
    _, pages = rpc.lock.r.data.prepare()
    rows = {}
    for k, page in sorted(pages.items()):
        head = page["T"][0]
        rows[k] = {
            "emitter": head[0],
            "errors": head[3][1],
            "truth": labels[k]["service"],
            "answers": {
                arm: (drafts[k][arm]["service"], drafts[k][arm]["dispatch"] == "send")
                for arm in ("TL", "ML")
            },
        }
    return rows


def build():
    inputs = re2()
    return {
        "re2_logs": veto_logs.DIGEST,
        "re2_drafts": archive.DIGEST,
        "re2_trace": picks.DIGEST,
        "re3_drafts": rpc.DIGEST,
        "re2": evaluate(inputs, veto_logs.verified()),
        "re3": evaluate(re3(), rpc.lock.logs.verified()),
    }


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and h.encode(doc) == h.encode(build()))
    return doc


if __name__ == "__main__":
    doc = verified()
    for key in ("re2", "re3"):
        d = doc[key]
        print(
            key,
            [
                len(d[name])
                for name in ("positive", "missing_trace", "missing_log", "zero_log")
            ],
        )
        for name, stats in d["rules"].items():
            print(
                name,
                stats["caught"],
                stats["blocked"],
                len(stats["caught_cases"]),
                len(stats["blocked_cases"]),
                len(stats["oracle"]),
                len(stats["skipped"]),
                stats["random"],
            )
