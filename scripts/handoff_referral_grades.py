"""R262. Upper bounds under the same report version and two independent V4 grades."""

from __future__ import annotations

from itertools import combinations

from scripts import handoff_referral as policy
from scripts import symptom_joint_score as grades

h, need = policy.h, policy.need
DOC = policy.DOC.with_name("HANDOFF_REFERRAL_GRADES.json")
DIGEST = "ef3442e5ae38183917ae1bf8a3667c7361cae8d96dca410b98d084f7e0037226"
OPTIONS = ("auto", "offered", "paper")
RULES = ("open", "known")
CRITERIA = ("success", "strict")


def candidates(items, manual, mode):
    need(mode in OPTIONS)
    if not manual or mode == "auto":
        return [tuple(i for i, (_, status) in items.items() if status == "auto")]
    choices = sorted(
        i for i, (_, status) in items.items() if status == "review" or mode == "paper"
    )
    return [v for n in range(len(choices) + 1) for v in combinations(choices, n)]


def allowed(items, version, rule):
    need(rule in RULES)
    return all(
        items[i][0] == "extra" or (rule == "open" and items[i][0] == "unlabeled")
        for i in version
    )


def pass_pair(pair, metric):
    need(len(pair) == 2 and all(x is not None for x in pair))
    return [int(v[metric]) for v in pair]


def evaluate_one(row, marks, metric):
    items = {int(k): v for k, v in row["items"].items()}
    manual = row["manual"]
    (automatic,) = candidates(items, manual, "auto")
    original = pass_pair(marks[()], metric)
    actual = pass_pair(marks[automatic], metric)
    out = {
        "old": original,
        "now": actual,
        "manual": manual,
        "withdraw": list(automatic),
    }
    for rule in RULES:
        counts = []
        for mode in OPTIONS:
            versions = candidates(items, manual, mode)
            valid = [v for v in versions if allowed(items, v, rule)]
            counts.append(any(all(pass_pair(marks[v], metric)) for v in valid))
        need(counts == sorted(counts))
        out[rule] = [int(not allowed(items, automatic, rule)), *map(int, counts)]
    return out


def group(rows):
    def delta(i):
        a = sum(r["old"][i] for r in rows)
        b = sum(r["now"][i] for r in rows)
        saved = sum(r["now"][i] > r["old"][i] for r in rows)
        lost = sum(r["now"][i] < r["old"][i] for r in rows)
        need(a + saved - lost == b)
        return [a, b, saved, lost]

    return {
        "size": len(rows),
        "grades": [delta(i) for i in (0, 1)],
        "pending": sum(r["manual"] for r in rows),
        "both": sum(all(r["now"]) for r in rows),
        **{
            rule: [sum(c) for c in zip(*(r[rule] for r in rows), strict=True)]
            for rule in RULES
        },
    }


def compare(whole, selective):
    need(whole.keys() == selective.keys())

    def miss(rule, i):
        return sorted(
            k for k, r in whole.items() if r[rule][i] and not selective[k][rule][i]
        )

    return {
        rule: {mode: miss(rule, i) for i, mode in enumerate(OPTIONS[1:], 2)}
        for rule in RULES
    }


def compute():
    trials = policy.check()
    source = h.get(grades.DOC)
    need(h.digest(source) == grades.DIGEST)
    _, all_marks = grades.read(source)
    slots, groups, _, _ = grades.j.prev.score.previous.archive()
    versions = grades.j.all_versions()
    need(len(slots) == 84 and len(all_marks) == 274 and set(slots) == set(versions))
    marks = {
        k: {v: [all_marks[k, v, i] for i in (1, 2)] for v in codes}
        for k, codes in versions.items()
    }
    groups = {**groups, "all": set(slots)}
    out = []
    for trial in trials:
        totals = {}
        for metric in CRITERIA:
            flows = {}
            summary = {}
            for arm in policy.ARMS:
                table = trial[arm]["table"]
                need(set(table) == {k for k, v in slots.items() if v})
                default = {"items": {}, "manual": False}
                f = {
                    k: evaluate_one(table.get(k, default), marks[k], metric)
                    for k in slots
                }
                flows[arm] = f
                summary[arm] = {
                    g: group([f[k] for k in cases]) for g, cases in groups.items()
                }
            totals[metric] = {
                "policies": summary,
                "opportunity": compare(flows["refer"], flows["guard"]),
            }
        out.append(totals)
    return out


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and compute() == data)
    return data


if __name__ == "__main__":
    print(h.encode(check()))
