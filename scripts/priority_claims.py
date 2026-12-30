"""R312. Can another operator find the stated service and return in cited log requests?"""

from __future__ import annotations

import re
from collections import Counter
from fractions import Fraction
from math import comb, prod
from random import Random

from scripts import priority_review_score as prev
from triage import boutique, trajectory
from triage.redecision import require

trial, h = prev.trial, prev.h
DOC = prev.DOC.with_name("PRIORITY_CLAIMS.json")
DIGEST = "0c821c99bedcf9533aa38a4a2302bd05fd890f99bb013a7ad33451700154214a"
BLIND = "abe24a72f8614547e4e9abb52bc57344adf0aef5bbb8baf573f44ae47b062df7"
TAGS = {v: k for k, v in {**trial.STATES, **trial.ERRORS}.items()}
FIND = re.compile("|".join(map(re.escape, TAGS)))
NEGATIVE = re.compile(
    r"不|没有|并非|未见|未必|未曾|排除|不清楚|不能|可能|如果|假设|是否|若|无从|缺乏|未能|也许|未查空|为何|哪次|[?？]"
)
CODES = re.compile(r"(?i)(?<![a-z0-9])L\d{3}(?![a-z0-9])")


def narrow(text):
    """Accept only one named workload and one literal positive outcome per clause."""
    facts = set()
    for sentence in re.split(r"[，,。；;！!\n]", text):
        services = trajectory.services(sentence)
        outcomes = FIND.findall(sentence)
        if len(services) == len(outcomes) == 1 and not NEGATIVE.search(sentence):
            facts.add((services[0], TAGS[outcomes[0]]))
    return [list(row) for row in sorted(facts)]


def handoffs(root):
    """Verify the exact R311 rewrites without loading grades."""
    papers = trial.inputs()
    stage = trial.reviews(papers)
    require(h.digest(stage.seal()) == trial.REVIEW)
    folder = root / "priority311" / "reviews"
    rows = trial.engine.execute(stage, folder)
    values = trial.audit.readback(stage, folder, rows)
    jobs = [k for k, (_, arm, _) in stage.jobs.items() if arm == "B"]
    require(len(jobs) == 30)
    Random(312).shuffle(jobs)
    blind, details = {}, {}
    for i, k in enumerate(jobs, 1):
        label = f"b{i:02}"
        value = values.get(tuple(stage.jobs[k]))
        text = CODES.sub("〔编号〕", value["basis"]) if value else None
        if text is not None:
            h.safe(text)
            require(not CODES.search(text))
        blind[label] = text
        marks = rows[k]["marks"]
        details[label] = {
            "job": k,
            "episode": stage.jobs[k][0],
            "rep": stage.jobs[k][2],
            "basis_hash": h.digest(text),
            "refs": marks["refs"] if marks else None,
            "rule": narrow(text or ""),
        }
    tables = {
        name: {
            k: [turn, svc, TAGS[state]]
            for k, (turn, svc, state) in p["查询记录"]["记录"].items()
        }
        for name, p in sorted(papers.items())
    }
    return blind, details, tables


def chance(population, needed, take):
    """Exact probability that a uniform subset covers every distinct required pair."""
    require(0 <= take <= len(population))
    counts = Counter(population)
    if len(needed) > take or not needed <= counts.keys():
        return Fraction(0)
    rest = len(population) - sum(counts[p] for p in needed)
    ways = [comb(rest, i) for i in range(take + 1)]
    for p in sorted(needed, key=repr):
        m = counts[p]
        ways = [
            sum(ways[i - j] * comb(m, j) for j in range(1, min(i, m) + 1))
            for i in range(take + 1)
        ]
    return Fraction(ways[take], comb(len(population), take))


def record(table, refs, claims):
    all_pairs = {k: (s, state) for k, (_, s, state) in table.items()}
    cited = refs or []
    require(len(cited) == len(set(cited)) and set(cited) <= table.keys())
    observed = [all_pairs[k] for k in cited]
    needed = set(map(tuple, claims))
    require(len(needed) == len(claims))
    require(all(s in boutique.SERVICES and v in TAGS.values() for s, v in needed))
    later = []
    for k in cited:
        turn, s, v = table[k]
        if (
            s
            and v in trial.ERRORS
            and any(
                t > turn and other == s and outcome == "data"
                for t, other, outcome in table.values()
            )
        ):
            later.append(k)
    result = {
        "references": "invalid" if refs is None else "listed" if refs else "empty",
        "later_data": later,
    }
    if not needed:
        return result
    count = Counter(s for s, _ in observed)
    uniform = chance(list(all_pairs.values()), needed, len(observed))
    same = prod(
        chance(
            [p for p in all_pairs.values() if p[0] == svc],
            {p for p in needed if p[0] == svc},
            count[svc],
        )
        for svc in sorted({s for s, _ in needed})
    )
    missing = needed - set(observed)
    absent = missing - set(all_pairs.values())
    require(bool(same) or missing)
    require(same != 1 or not missing)
    return {
        **result,
        "covered": not missing,
        "absent": [list(p) for p in sorted(absent)],
        "uncited": [list(p) for p in sorted(missing - absent)],
        "uniform": str(uniform),
        "same": str(same),
    }


def effect(rows):
    usable = [r for r in rows if "covered" in r]
    hits = sum(r["covered"] for r in usable)
    same = [Fraction(r["same"]) for r in usable]
    return {
        "n": len(rows),
        "eligible": len(usable),
        "covered": hits,
        "no_support": sum(bool(r["absent"]) for r in usable),
        "not_cited": sum(bool(r["uncited"]) for r in usable),
        "no_valid_ref": sum(r["references"] != "listed" for r in usable),
        "uniform": str(sum(Fraction(r["uniform"]) for r in usable)),
        "same": str(sum(same)),
        "certain": same.count(1),
        "impossible": same.count(0),
        "variable": sum(0 < p < 1 for p in same),
        "delta": str(hits - sum(same)),
    }


def score(data):
    rows, tables = data["details"], data["tables"]
    require(data["review_digest"] == trial.REVIEW and sorted(tables) == prev.roster())
    require(
        data["labels_digest"] == BLIND
        and h.digest({k: [d["basis_hash"], d["read"]] for k, d in rows.items()})
        == BLIND
    )
    require(len(rows) == len({r["job"] for r in rows.values()}) == 30)
    require(
        {(r["episode"], r["rep"]) for r in rows.values()}
        == {(s, i) for s in tables for i in (1, 2)}
    )
    require(sum(map(len, tables.values())) == 419)
    for table in tables.values():
        for k, (t, s, v) in table.items():
            require(re.fullmatch(r"L\d{3}", k) and type(t) is int and t > 0)
            require((s is None or s in boutique.SERVICES) and v in TAGS.values())
    decisions = {}
    base = Counter()
    gold, rule = set(), set()
    for k, d in rows.items():
        x = d["read"]
        if isinstance(x, list):
            require(x)
            base["stated"] += 1
            gold.update((k, *v) for v in x)
        else:
            require(x in ("none", "ambiguous", "missing"))
            base[x] += 1
        require((x == "missing") == (d["basis_hash"] == h.digest(None)))
        rule.update((k, *v) for v in d["rule"])
        decisions[k] = record(
            tables[d["episode"]], d["refs"], x if isinstance(x, list) else []
        )
    questions = {
        q: effect([decisions[k] for k, d in rows.items() if d["episode"][:4] == q])
        for q in trial.CASES
    }
    total = effect(list(decisions.values()))
    both = [
        s
        for s in tables
        if all(
            decisions[k].get("covered") for k, d in rows.items() if d["episode"] == s
        )
    ]
    return {
        "read": dict(sorted(base.items())),
        "all": total,
        "both": both,
        "questions": questions,
        "later_data": sum(bool(d["later_data"]) for d in decisions.values()),
        "extra": [list(p) for p in sorted(rule - gold)],
        "miss": [list(p) for p in sorted(gold - rule)],
        "match": len(gold & rule),
        "eligible_for_follow_up": bool(
            total["variable"]
            and Fraction(total["delta"]) > 0
            and sum(Fraction(q["delta"]) > 0 for q in questions.values()) >= 2
        ),
        "by_read": decisions,
    }


def recover(root, labels):
    _, details, tables = handoffs(root)
    require(details.keys() == labels.keys())
    for k, row in details.items():
        row["read"] = labels[k]
    data = {
        "review_digest": trial.REVIEW,
        "labels_digest": BLIND,
        "details": details,
        "tables": tables,
    }
    return {"data": data, "results": score(data)}


def verified():
    saved = h.get(DOC)
    require(h.digest(saved) == DIGEST and saved["results"] == score(saved["data"]))
    return saved["results"]


if __name__ == "__main__":
    print(verified()["all"])
