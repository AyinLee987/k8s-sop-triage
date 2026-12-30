"""R300. Separate unsupported statements, lost observability and executed repairs."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts import checkout_handoff as trial

b, h, need = trial.b, trial.h, trial.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_HANDOFF_REPLAY.json"
DIGEST = "41b772adb08eaec131ab322a2c454a45a5957f98a11f538547273f695fd018f7"


def validate(s):
    need(type(s) is str and len(s) == 3 and set(s) <= set("+-?"))


def mark(answer, visible, truth):
    """A lucky hit with an unresolved component gets no grounded credit."""
    validate(visible)
    validate(truth)
    need(
        "?" not in truth
        and all(s == "?" or s == g for s, g in zip(visible, truth, strict=True))
    )
    if answer is None:
        return {"missing": 1}
    validate(answer)
    result = Counter(
        {
            "complete": int(answer == visible and "?" not in visible),
            "faithful": int(answer == visible),
            "determined": int("?" not in visible),
            "match_private": int(answer == truth),
            "guess_all": int(answer == truth and "?" in visible),
        }
    )
    for k, (claim, allowed, real) in enumerate(
        zip(answer, visible, truth, strict=True)
    ):
        result["verifiable_points"] += allowed != "?"
        if claim == "?":
            result["unreported_points"] += allowed != "?"
            result["slow_left_open"] += real == "+"
            continue
        result["supported_points"] += claim == allowed
        if allowed == "?":
            result["unsupported_points"] += 1
            result["unsupported"] = 1
            result["lucky_points"] += claim == real
        elif allowed != claim:
            result["contradicted_points"] += 1
            result["contradicted"] = 1
        if claim != real:
            result["false_points"] += 1
            result["false"] = 1
            result["false_" + b.DIMS[k]] += 1
            result["missed_slow" if real == "+" else "extra_slow"] += 1
    return dict(result)


def partition(available, proposal, answers):
    """Do not count a decision as costly if no allowed query can complete it."""
    possible = [k for k in trial.CHOICES if "?" not in available[k]]
    if proposal is None:
        return "draft_missing", []
    if answers[proposal] is None:
        return "answer_missing", []
    if proposal not in possible:
        if not possible:
            return "limited", []
        saves = [k for k in possible if answers[k] == available[k]]
        return "choice", saves
    return ("success" if answers[proposal] == available[proposal] else "reading"), []


def transitions(a, z, truth):
    if a is None or z is None:
        return {"unpaired": 1}
    changes = Counter()
    for x, y, t in zip(a, z, truth, strict=True):
        before = "open" if x == "?" else "right" if x == t else "wrong"
        after = "open" if y == "?" else "right" if y == t else "wrong"
        changes[before + "_to_" + after] += 1
    return changes


def observed(part, stage):
    need(
        part["seal"] == stage.seal()
        and part["jobs"] == stage.jobs
        and part["rows"].keys() == stage.jobs.keys()
    )
    for row in part["rows"].values():
        need((row["marks"] is None) == bool(row["issue"]))
    return part["rows"]


def samples(batch, data):
    first = trial.initial(batch)
    init = observed(data["first"], first)
    ready = trial.healthy(init)
    need(("last" in data) == ready)
    answers = {}
    complete = False
    if ready:
        last = trial.follow(batch, init)
        final = observed(data["last"], last)
        complete = trial.healthy(final)
        for j, (i, c) in last.jobs.items():
            answers[i, c] = final[j]["marks"]
    need(data["ok"] == complete)
    out = {}
    for j, (i, menu) in first.jobs.items():
        draft = init[j]["marks"]
        prior, ask = (None, None) if draft is None else draft
        need(ask is None or ask in trial.CHOICES)
        out[i] = (menu, prior, ask, {c: answers.get((i, c)) for c in trial.CHOICES})
    return out


def contexts():
    data = b.audit.check()["entries"]
    units = [u for u in data if u["seq"] >= 2]
    refs = b.check()["20"]["rows"]
    rows = b.audit.rows(data)
    out = {}
    for i, (v, row, unit) in enumerate(zip(refs, rows, units, strict=True)):
        true = b.states(b.facts(unit["spans"]))
        need(true == "".join("+" if k in row["arm"] else "-" for k in b.DIMS))
        out[i] = (row["arm"], true, {k: v[k][0] for k in (*trial.CHOICES, "both")})
    return out


def first_invalid(initial, end):
    for name, score in (("draft", initial), ("answer", end)):
        if score.get("missing"):
            return "missing"
        if score.get("unsupported") or score.get("contradicted"):
            return name
    return "none"


def change(before, after):
    if before.get("missing") or after.get("missing"):
        return "missing"
    return {(1, 1): "both", (1, 0): "loss", (0, 1): "gain", (0, 0): "neither"}[
        before["complete"], after["complete"]
    ]


def derive(data):
    need(trial.freeze() == trial.LOCK)
    records = contexts()
    cohort = trial.cohort()
    total = Counter()
    efforts = Counter()
    by_arm = {}
    by_menu = {}
    lanes = {}
    initial_to_final = Counter()
    reread_to_final = Counter()
    table = {}
    seen = set()
    for num in range(1, len(data["waves"]) + 1):
        part = data["waves"][str(num)]
        need(part["ok"] or num == len(data["waves"]))
        for k in ("first", "last"):
            if k not in part:
                continue
            z = part[k]
            efforts.update(
                dict(
                    zip(("input", "output", "cached"), z["usage"]["total"], strict=True)
                )
            )
            efforts["reconnects"] += z["usage"]["reconnects"]
            efforts["attempts"] += len(z["rows"])
        for i, (menu, prior, ask, answers) in samples(num, part).items():
            need(i not in seen)
            seen.add(i)
            arm, truth, refs = records[i]
            status, saves = partition(refs, ask, answers)
            total[status] += 1
            total["recovered_choice"] += bool(saves)
            total["possible"] += any("?" not in refs[c] for c in trial.CHOICES)
            total["reachable_both"] += "?" not in refs["both"]
            total["query_" + str(ask)] += 1
            edge = cohort[i]["T"]
            # No C-only result can decide R if the tail's lower bound already
            # reaches 50. R can be zero or the whole tail, D absorbs the rest.
            known_limit = edge is not None and edge - 20 * b.MS >= b.LIMIT
            if known_limit:
                need(refs["C"][-1] == "?")
                total["tail_long"] += 1
                total["long_" + str(ask)] += 1
            if status == "choice" and (ask == "logs" or ask == "C" and known_limit):
                total["insufficient_in_advance"] += 1
                total["saved_in_advance"] += bool(saves)
            if ask:
                by_menu.setdefault(menu, Counter())[ask] += 1
                total["avoidable_reads"] += ask != "logs" and "?" not in refs["logs"]
                total["avoidable_with_omission"] += (
                    ask != "logs" and "?" not in refs["logs"] and "?" in prior
                )
                total["avoidable_rechecked"] += (
                    ask != "logs"
                    and "?" not in refs["logs"]
                    and answers["logs"] == refs["logs"]
                )
                total["prior_omission"] += any(
                    a == "?" and z != "?"
                    for a, z in zip(prior, refs["logs"], strict=True)
                )
                total["chosen_sufficient"] += "?" not in refs[ask]
            paths = {
                "draft": (prior, "logs"),
                **{k: (answers[k], k) for k in trial.CHOICES},
                "chosen": (answers.get(ask), ask or "logs"),
            }
            scores = {}
            for k, (ans, view) in paths.items():
                val = mark(ans, refs[view], truth)
                scores[k] = val
                lanes.setdefault(k, Counter()).update(val)
            tag = first_invalid(scores["draft"], scores["chosen"])
            total["invalid_" + tag] += 1
            total["vs_reread_" + change(scores["logs"], scores["chosen"])] += 1
            trans = transitions(prior, answers.get(ask), truth)
            initial_to_final.update(trans)
            reread_to_final.update(
                transitions(answers["logs"], answers.get(ask), truth)
            )
            group = by_arm.setdefault(arm, Counter())
            group[status] += 1
            group["orders"] += 1
            group[str(ask)] += 1
            group["saved"] += bool(saves)
            group["unreported_slow"] += scores["chosen"].get("slow_left_open", 0)
            group["excluded_slow"] += scores["chosen"].get("missed_slow", 0)
            group["added_slow"] += scores["chosen"].get("extra_slow", 0)
            group["faithful"] += scores["chosen"].get("faithful", 0)
            table[str(i)] = {"status": status, "saves": saves, "first_invalid": tag}
    need(1 <= len(data["waves"]) <= 3 and len(seen) == 24 * len(data["waves"]))
    return {
        "total": dict(total),
        "usage": dict(efforts),
        "arms": {k: dict(v) for k, v in by_arm.items()},
        "menus": {k: dict(v) for k, v in by_menu.items()},
        "paths": {k: dict(v) for k, v in lanes.items()},
        "draft_to_chosen": dict(initial_to_final),
        "reread_to_chosen": dict(reread_to_final),
        "table": table,
    }


def recover(root, n=3):
    waves = {}
    for batch in range(1, n + 1):
        value = trial.collect(root, batch)
        waves[str(batch)] = value
        if not value["ok"]:
            break
    data = {"waves": waves}
    data["summary"] = derive(data)
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["summary"] == derive(data))
    return data


if __name__ == "__main__":
    print(h.encode({k: v for k, v in check()["summary"].items() if k != "table"}))
