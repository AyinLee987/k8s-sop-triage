"""R302. Check actual second-page choices against verified completion subsets."""

from __future__ import annotations

from collections import Counter

from scripts import monitor_action_witness as w

h, a, need = w.h, w.a, w.need
DOC = w.DOC.with_name("MONITOR_PAGE_SUPERSETS.json")
DIGEST = "759cf10f356ea192ce771c4186150230971c0d8f56dae6615b67a340327a47fe"
PROOF = "7a7d63dc130bb8764f5a7f961bf9d7cadb90770ee70629782ceafaa0f253c8c4"
RULES = ("keep", "empty", "preserve", "uncapped", "number")


def pick(rule, proposed, costs, proof):
    """No access to counts of missing requests or percentiles."""
    need(rule in RULES)
    if not proof["safe"] or rule == "keep":
        return proposed
    idx = {item[0]: item for item in proof["changes"]}
    _, qty, _, removed = idx[proposed]
    if rule != "empty":
        options = [
            i
            for j, (i, n, _, _) in enumerate(idx.values())
            if n > qty
            and (rule == "uncapped" or costs[i][0] <= costs[proposed][0])
            and (rule == "number" or removed[j] == 0)
        ]
        if options:
            return min(options, key=lambda i: (-idx[i][1], *costs[i]))
    return proposed if qty else None


def validate(proof, case, start):
    ids = [i for i in range(1, len(case["pages"]) + 1) if i != start]
    need([r[0] for r in proof["changes"]] == ids)
    need(proof["safe"] == all(r[2] == 0 for r in proof["changes"]))
    before = a.effects(case, (start,))[0]
    for j, (i, n, lost, removed) in enumerate(proof["changes"]):
        need(n == a.effects(case, (start, i))[0] - before)
        need(
            len(removed) == len(ids)
            and removed[j] == 0
            and min(removed) >= 0
            and lost >= 0
        )
        for k, (_, delta, _, back) in enumerate(proof["changes"]):
            need(removed[k] - back[j] == n - delta)
    return {i: (case["pages"][i - 1][2], case["pages"][i - 1][0]) for i in ids}


def apply(case, path, proof, policy):
    old = a.effects(case, path)
    changed = path
    lost = 0
    if len(path) == 2:
        start, proposed = path
        costs = validate(proof, case, start)
        selected = pick(policy, proposed, costs, proof)
        changed = (start, selected) if selected else (start,)
        idx = {item[0]: item for item in proof["changes"]}
        _, n, retracted, removed = idx[proposed]
        lost = removed[list(idx).index(selected)] if selected else n + retracted
    new = a.effects(case, changed)
    prev, next_loss = a.loss(case, path), a.loss(case, changed)
    values = {
        "orders": 1,
        "completed": int(not next_loss),
        "gained": int(bool(prev) and not next_loss),
        "broken": int(not prev and bool(next_loss)),
        "blocked": int(bool(a.best_loss(case, ()))),
        "swapped": int(changed != path and len(changed) == 2),
        "skipped": len(path) - len(changed),
        "token_change": a.score.cost(case, a.mask(changed))
        - a.score.cost(case, a.mask(path)),
        "removed": lost,
        "drops": int(lost > 0),
        "lower": int(any(u < v for u, v in zip(new[1:], old[1:], strict=True))),
        "raised": int(any(u > v for u, v in zip(new[1:], old[1:], strict=True))),
        "pages": len(changed),
    }
    if policy != "uncapped":
        need(values["token_change"] <= 0)
    return values, {
        "calls": [case["pages"][i - 1][0] for i in changed],
        "after": new,
        "loss": next_loss,
        "removed": lost,
    }


def derive(rows):
    need(h.digest(rows) == PROOF)
    index = {(stage, n, i): proof for stage, n, i, proof in rows}
    used = set()
    totals = {}
    detail = []
    for stage, name, arm, case, path in w.cases():
        proof = None
        if len(path) == 2:
            key = stage, name, path[0]
            proof = index[key]
            used.add(key)
        group = totals.setdefault(stage, {k: Counter() for k in RULES})
        changes = {}
        for k in RULES:
            stats, item = apply(case, path, proof, k)
            group[k].update(stats)
            if k == "keep" or item != changes["keep"]:
                changes[k] = item
        detail.append([stage, name, arm, changes])
    need(len(used) == len(index) == len(rows))
    return {
        "stats": {k: {s: dict(x) for s, x in v.items()} for k, v in totals.items()},
        "detail": detail,
    }


def recover(root):
    proof = h.get(root / "proof302.json")
    return {"proof": proof, "results": derive(proof)}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and derive(data["proof"]) == data["results"])
    return data


if __name__ == "__main__":
    print(h.encode(check()["results"]["stats"]))
