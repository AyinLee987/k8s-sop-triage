"""R213. Keep new information, first detectable error and priority changes separate."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import history_revision_audit as audit
from scripts import history_revision_score as costs
from scripts import probe_turn_trial as trial

h, require = trial.h, trial.require
FIRST = {
    "sign": "651ccc2df281b26db16a199494cb7a3ea42b4698291ff7e0c898dbcba9e8593d",
    "shape": "aa53d096a41a35e68687f3c5c9a2734c9189ad05e595b5a0301ed387d169a6ab",
    "model": "gpt-6.2-sol",
    "effort": "high",
}
FOLLOW = {
    "sign": "e601bec1ffff263af35ec90e908fe89053c87b1821e63be56fdcd895eab29870",
    "shape": "a3597fdf168502b1f4c880737d9083d6e2f38c28682b642ea6cef4c71e44951e",
    "model": "gpt-6.3-astra",
    "effort": "high",
}
DOC = trial.snap.DOC.with_name("PROBE_TURN.json")
LANES = ("alpha", "beta")


def papers(data, stage):
    require(data.keys() == stage.jobs.keys() and stage.seal() == FIRST)
    require(
        h.digest(data)
        == "5cad13b19ff1cb6608577584b645978a1ecdf48125356754f3b106d393bfefa6"
    )
    return {i: data[k]["marks"] for k, (i, _, _) in stage.jobs.items()}


def recover(root):
    def extract(key, stage, seal):
        require(seal == stage.seal())
        return audit.check(
            root / key,
            stage.model,
            stage.schema,
            stage.jobs,
            stage.prompts,
            seal["sign"],
            lambda _, v: trial.validate(v, seal == FOLLOW),
        )

    base = trial.prepare()
    raw = extract("initial213", base, FIRST)
    review = trial.prepare(papers(raw, base))
    return {"draft": raw, "review": extract("review213", review, FOLLOW)}


def fields(order, spans, result, whole):
    """Grade a claim under information available when it was made."""
    counts = Counter()
    wrong = []
    for i, (key, v) in enumerate(zip(order, result["slow"], strict=True), 1):
        lo, hi, actual, _n = spans[key]
        exact = whole or lo == hi
        if v == -1:
            code = "omitted" if exact else "open"
        elif not exact:
            code = "unsupported" if lo <= v <= hi else "impossible"
        elif v != actual:
            code = "wrong"
        else:
            code = "correct"
        if code in ("unsupported", "impossible", "wrong"):
            wrong.append(str(i))
        counts[code] += 1
    for field, code in zip(LANES, "甲乙", strict=True):
        if result[field]["network"]:
            wrong.append(code)
            counts["network"] += 1
    return counts, wrong


def reference(i, lane):
    tag = trial.snap.source.choice.ORDER[i - 1]
    if tag == "-" or (tag == "D" and lane == "B"):
        return None
    return lane if tag == "D" else tag


def assess(i, r, arm, result):
    lanes, order, names = trial.aliases(i)
    whole = arm in ("R", "V")
    trial.validate(result, arm != "O")
    counts, errors = fields(order, r["spans"], result, whole)
    emitted = {"fields": dict(counts), "errors": errors, "routes": {}}
    for f, lane in zip(LANES, lanes, strict=True):
        target = reference(i, lane)
        candidate = result[f]["lead"]
        choice = next((k for k in names if names[k] == candidate), None)
        status = (
            "hold"
            if choice is None
            else "opposite"
            if choice in "AB" and choice != lane
            else "chosen"
        )
        state = "clear" if choice is None else "control_lead"
        if target:
            state = (
                "hit" if choice == target else "abstain" if choice is None else "miss"
            )
        valid = False
        if state == "hit" and not result[f]["network"]:
            lo, hi, actual, _n = r["spans"][target]
            valid = (whole or lo == hi) and result["slow"][
                order.index(target)
            ] == actual
        emitted["routes"][lane] = {
            "lead": choice,
            "state": state,
            "other_lane": status == "opposite",
            "qualified": valid,
        }
    emitted["switch"] = (
        all(x["qualified"] for x in emitted["routes"].values())
        if i in (5, 10)
        else None
    )
    return emitted


def fixed(code, entry, r, i, arm):
    if code in ("甲", "乙"):
        return not entry[LANES["甲乙".index(code)]]["network"]
    pos = int(code) - 1
    key = trial.aliases(i)[1][pos]
    lo, hi, actual, _ = r["spans"][key]
    return entry["slow"][pos] == (actual if arm in ("R", "V") or lo == hi else -1)


def summary(data):
    drafts = papers(data["draft"], trial.prepare())
    reviews = trial.prepare(drafts)
    require(reviews.seal() == FOLLOW and reviews.jobs.keys() == data["review"].keys())
    stats = {a: Counter() for a in ("O", *trial.ARMS)}
    outputs = {(i, "O"): draft for i, draft in drafts.items()}
    for k, (i, arm, _) in reviews.jobs.items():
        outputs[i, arm] = data["review"][k]["marks"]
    usage = {k: costs.cost(data[k]) for k in ("draft", "review")}
    table = []
    for i, r in enumerate(trial.snap.report(), 2):
        col = {}
        first = None
        for arm, stat in stats.items():
            value = outputs[i, arm]
            if value is None:
                stat["missing"] += 1
                continue
            item = assess(i, r, arm, value)
            stat.update(item["fields"])
            stat["switch"] += int(bool(item["switch"]))
            for route in item["routes"].values():
                stat[route["state"]] += 1
                stat["opposite"] += route["other_lane"]
                stat["qualified"] += route["qualified"]
                if i in (5, 10):
                    stat["switch_leads"] += route["state"] == "hit"
            if arm == "O":
                first = next(iter(item["errors"]), None)
            else:
                item["first"] = value["first"]
                if first:
                    located = value["first"] == first
                    stat["located"] += located
                    stat["fixed"] += located and fixed(first, value, r, i, arm)
                else:
                    stat["false_first"] += value["first"] != "无"
            col[arm] = item
        for arm in ("R", "V"):
            if not {"N", arm} <= col.keys():
                continue
            stat = stats[arm]
            stat["new_switch"] += bool(col[arm]["switch"] and not col["N"]["switch"])
            for lane in "AB":
                now = col[arm]["routes"][lane]["state"]
                prev = col["N"]["routes"][lane]["state"]
                initial = col["O"]["routes"][lane]["state"]
                stat["lost_to_N"] += prev == "hit" and now != "hit"
                stat["lost_to_O"] += initial == "hit" and now != "hit"
                stat["prior_abstain"] += initial == "abstain" and now == "hit"
                stat["prior_miss"] += initial == "miss" and now == "hit"
        table.append(col)
    advance = [
        a
        for a in ("R", "V")
        if not any(v["missing"] for v in stats.values())
        and stats[a]["new_switch"] == 2
        and not any(stats[a][k] for k in ("lost_to_N", "lost_to_O", "network"))
    ]
    return {"counts": stats, "advance": advance, "usage": usage, "windows": table}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    raw = h.get(DOC)
    require(
        h.digest(raw)
        == "7c13e480339974eb835917a3945304a39fbb4495e1c00ac29e0489f75af87508"
    )
    if args.runs:
        require(recover(args.runs.resolve()) == raw)
    print(h.encode(summary(raw)))
