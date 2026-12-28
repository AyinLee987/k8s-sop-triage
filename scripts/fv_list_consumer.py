"""Compare what full-text and list-only readers can verify in a single frozen FV incident."""

import json
import random
from copy import deepcopy

from scripts import fv_handoff as review
from scripts import fv_handoff_eval as grader
from scripts.harness_session import digest, encode
from scripts.p0_step_trial import seal

CASE = "FV02"
SEED = 2026122824
ARMS = ("original", "all")
VIEWS = ("full", "list")
EXTRA = """本次只能依据收到的内容评分。只出现服务名或作为调用方出现，不算指认其为故障端。材料外是否另有解释未知，不可补全。若所评原因没有被指认为异常源，按未提规则处理。quote 用于核实位置。各真因另交 mechanism_quote 核对机制，位置为对时从可见内容某一字段连续逐字摘取至少八个字符，可以与位置引文相同。位置不为对时 mechanism_quote 填未提及。"""
PROMPT = review.TASK.replace("评一份完整答卷", "评本次可见的答卷内容") + "\n" + EXTRA
SHAPE = deepcopy(review.GRADE)
ITEM = SHAPE["properties"]["causes"]["items"]
ITEM["properties"]["mechanism_quote"] = {"type": "string"}
ITEM["required"].append("mechanism_quote")


def render(text, mode):
    if mode == "full":
        return text
    if mode != "list":
        raise ValueError("bad visibility")
    _, body, _ = review.unpack(text)
    value = {"root_causes": body["root_causes"]}
    return "```json\n" + json.dumps(value, ensure_ascii=False, indent=2) + "\n```"


def reference(text):
    """Empty appendix only for internal verification with the earlier scoring function."""
    before, body, after = review.unpack(text)
    if review.NOTE in body:
        return text
    if set(body) != {"root_causes"}:
        raise ValueError("unexpected partial report")
    body[review.NOTE] = []
    return before + json.dumps(body, ensure_ascii=False, indent=2) + after


def fields(text, quote):
    before, body, _ = review.unpack(text)
    if quote == "未提及":
        return []
    found = []
    if quote in before[: before.rstrip().rfind("\n") + 1]:
        found.append("prose")
    for k, v in body.items():
        if k in (review.NOTE, "root_causes"):
            group = "notes" if k == review.NOTE else "roots"
            for i, item in enumerate(v, 1):
                for key, val in item.items():
                    if key != "object" and grader._contains(val, quote):
                        found.append(f"{group}.{i}.{key}")
        elif grader._contains(v, quote):
            found.append(k)
    return sorted(found)


def score(text, truth, result):
    base = grader.regrade(reference(text), truth, result)
    targets = []
    for claim in result["causes"]:
        pos = fields(text, claim["quote"])
        mq = claim["mechanism_quote"]
        why = fields(text, mq)
        valid = bool(pos) if claim["source"] != "未提" else claim["quote"] == "未提及"
        if claim["position"] == "对":
            valid = valid and bool(why) and len(mq.strip()) >= 8
        else:
            valid = valid and mq == "未提及"
        targets.append(
            {
                "position_fields": pos,
                "mechanism_fields": why,
                "verified": valid,
                "position": claim["position"],
                "mechanism": claim["mechanism"],
            }
        )
    if not all(t["verified"] for t in targets) or base["bad_quotes"]:
        base["passed"] = None
    return {"overall": base, "targets": targets}


def packet(text, truth, rules):
    targets = [t["object"]["name"] for t in review._targets(truth)]
    raw = encode({"rules": rules, "truth": truth, "targets": targets, "answer": text})
    return review.check(PROMPT + "\n" + raw)


def source(lab, parent, archive):
    old = grader.reconcile(lab, parent, archive, audit=True)["rows"]
    _, bank, texts, plan, _ = review.execute(lab, parent, archive, audit=True)
    truth = bank[CASE]
    if [(t["object"]["name"], t["mechanism"]) for t in review._targets(truth)] != [
        ("frontend", "cpu"),
        ("currencyservice", "network"),
    ]:
        raise ValueError("reference changed")
    selected = {}
    for case, who, arm, rep, k, moves in plan["table"]:
        if case != CASE or arm not in ARMS:
            continue
        text = texts[case, k]
        if (
            moves != {"2": arm == "all"}
            or selected.setdefault((who, arm), text) != text
        ):
            raise ValueError("edit changed")
        check = [
            r
            for r in old
            if r["version"] == k
            and r["case"] == CASE
            and r["author"] == who
            and r["arm"] == arm
            and r["actor_rep"] == rep
        ]
        if len(check) != 2 or any(r["true_out"] != int(arm == "all") for r in check):
            raise ValueError("binding changed")
    if len(selected) != 4:
        raise ValueError("incomplete sample")
    for who in ("sol", "astra"):
        _, a, _ = review.unpack(selected[who, "original"])
        _, b, _ = review.unpack(selected[who, "all"])
        if len(a["root_causes"]) != 2 or b["root_causes"] != a["root_causes"][:1]:
            raise ValueError("main entry changed")
    return selected, truth, review.refs()[1]


def run(lab, parent, archive, folder, mode):
    selected, truth, rules = source(lab, parent, archive)
    tasks = {}
    groups = []
    for (who, arm), paper in sorted(selected.items()):
        for view in VIEWS:
            text = render(paper, view)
            prompt = packet(text, truth, rules)
            key = digest([prompt, SHAPE])
            tasks[key] = (text, prompt)
            groups.append([who, arm, view, key])
    rng = random.Random(SEED)
    schedule = []
    for rep in (1, 2):
        keys = sorted(tasks)
        rng.shuffle(keys)
        schedule.extend([[rep, k] for k in keys])
    config = {"groups": groups, "schedule": schedule}
    if mode == "freeze":
        folder.mkdir(exist_ok=False)
    seal(folder / "config.json", config, mode != "freeze")
    if mode == "freeze":
        return {"sessions": len(schedule), "digest": digest(config)}

    def one(slot):
        rep, k = schedule[slot]
        text, prompt = tasks[k]
        args = (folder / f"s{slot:02d}", prompt, SHAPE)
        if mode == "run":
            review.call(*args)
        session = review.verify_session(*args)
        return {
            "rep": rep,
            "key": k,
            "score": score(text, truth, session["result"]),
            **review.cost(session),
        }

    rows = review.pairwise(one, range(len(schedule)))
    seal(folder / "results.json", rows, mode == "audit")
    return {
        "sessions": len(rows),
        "invalid": sum(r["score"]["overall"]["passed"] is None for r in rows),
        "tokens": sum(r["tokens"] for r in rows),
    }


def publish(config, rows, stream):
    """Publish field locations and labels only. No raw reasons, prompts, or excerpts."""
    import csv

    index = {(row["key"], row["rep"]): row["score"] for row in rows}
    expected = {(key, rep) for _, _, _, key in config["groups"] for rep in (1, 2)}
    if len(rows) != len(index) or index.keys() != expected:
        raise ValueError("missing or duplicate judgment")
    table = csv.writer(stream, lineterminator="\n")
    table.writerow(
        [
            "author",
            "arm",
            "view",
            "rep",
            "frontend_location",
            "frontend_mechanism",
            "position_fields",
            "mechanism_fields",
            "frontend_quotes_match",
            "currency_location",
            "currency_mechanism",
            "extra",
            "conflict",
            "pass",
        ]
    )
    for author, arm, view, key in config["groups"]:
        for rep in (1, 2):
            scored = index[key, rep]
            a, b = scored["targets"]
            grade = scored["overall"]
            table.writerow(
                [
                    author,
                    arm,
                    view,
                    rep,
                    a["position"],
                    a["mechanism"],
                    "+".join(a["position_fields"]),
                    "+".join(a["mechanism_fields"]),
                    int(a["verified"]),
                    b["position"],
                    b["mechanism"],
                    grade["extra"],
                    int(grade["conflict"]),
                    "" if grade["passed"] is None else int(grade["passed"]),
                ]
            )


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["freeze", "run", "audit"])
    parser.add_argument(
        "--csv", action="store_true", help="export verified labels in audit mode"
    )
    for name in ("lab", "parent", "archive", "folder"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.csv and args.mode != "audit":
        parser.error("--csv requires audit")
    result = run(args.lab, args.parent, args.archive, args.folder, args.mode)
    if args.csv:
        import sys

        publish(
            review.get(args.folder / "config.json"),
            review.get(args.folder / "results.json"),
            sys.stdout,
        )
    else:
        print(encode(result))
