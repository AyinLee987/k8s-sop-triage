"""R272. Summary mentions request an additional review. They are not verdicts."""

from __future__ import annotations

import json
from collections import Counter
from math import comb

from scripts import grade_coverage as cov

p, v, h, need = cov.p, cov.v, cov.h, cov.need
flow = p.policy
DOC = cov.DOC.with_name("SUMMARY_REFERRAL.json")
DIGEST = "8386c488757deb267dbc7f0cc868c4917b34d92a5b63bcc664b24f825bbbfa14"
ALIASES = {
    "frontend": ("前端",),
    "productcatalogservice": ("商品目录", "商品服务"),
    "cartservice": ("购物车",),
    "currencyservice": ("货币", "换汇", "汇率"),
    "adservice": ("广告",),
    "recommendationservice": ("推荐",),
    "checkoutservice": ("结账", "下单服务"),
    "paymentservice": ("支付",),
    "emailservice": ("邮件",),
    "shippingservice": ("配送", "运费"),
    "redis-cart": ("购物车缓存",),
    "loadgenerator": ("压测", "负载生成"),
    "catalog-crawler": ("爬虫",),
    "promo-feed-sync": ("促销同步",),
    "uptime-checker": ("可用性检查",),
}
RULES = ("scope", "guard", "literal", "expanded", "literal_manual", "expanded_manual")


def clue(obj, summary):
    names = v.trajectory.object_services(obj)
    if len(names) != 1 or not isinstance(summary, str) or not summary.strip():
        return "fallback"
    name = names[0]
    if name in v.trajectory.services(summary):
        return "literal"
    if any(word in summary for word in ALIASES[name]):
        return "alias"
    return "none"


def triggered(tag, wide):
    need(tag in ("literal", "alias", "none", "fallback"))
    return tag in ("literal", "fallback") or wide and tag == "alias"


def select(proposal, clues, policy):
    need(policy in RULES)
    if not proposal or policy == "scope":
        return False
    if policy == "guard":
        return True
    return any(
        triggered(clues[str(i)], policy.startswith("expanded")) for i in proposal
    )


def extract(root):
    need(v.j.execute(root) == h.get(v.joint.DOC))
    ids, _ = v.joint.read(h.get(v.joint.DOC))
    slots = v.j.prev.score.previous.archive()[0]
    where = v.paths()
    need(set(ALIASES) == set(v.trajectory.SERVICES))
    found = {}
    for k, ix in sorted(slots.items()):
        if not ix:
            continue
        path = root / where[k, (), 1]
        req = h.get(path / "input.json")
        text = json.loads(req["prompt"].removeprefix(v.grade.INSTRUCTIONS))["answer"]
        need(
            req
            == {
                "prompt": v.grade.prompt(ids.get(k, k[:4]), text),
                "model": h.EDITOR,
                "effort": "high",
            }
        )
        obj, state = v.io.diagnosis_block(text)
        need(state == "complete")
        roots = obj["root_causes"]
        need([i for i, x in enumerate(roots, 1) if x["role"] == "secondary"] == ix)
        found[k] = {
            str(i): clue(roots[i - 1]["object"], obj.get("explanation")) for i in ix
        }
    need(len(found) == 33 and sum(map(len, found.values())) == 43)
    return found


def chance(offered, risky, n):
    need(risky <= offered and 0 <= n <= len(offered))
    return [
        comb(len(offered) - len(risky), n - len(risky)) if n >= len(risky) else 0,
        comb(len(offered), n),
    ]


def route(policy, primary, guard, clues):
    checked = set()
    waiting = set()
    actions = {}
    for k, proposal in primary.items():
        review = select(proposal, clues[k], policy)
        if review:
            checked.add(k)
        arm = (
            "refer"
            if review and policy.endswith("_manual")
            else "guard"
            if review
            else "scope"
        )
        state, _ = flow.route(arm, proposal, guard[k] if arm == "guard" else None)
        if state not in ("unchanged", "accept"):
            waiting.add(k)
        actions[k] = tuple(proposal) if state == "accept" else ()
    return checked, waiting, actions


def count(policy, primary, guard, clues, truth, pool, baseline):
    checked, waiting, actions = route(policy, primary, guard, clues)
    offered = {k for k, m in primary.items() if m}
    risky = {k for k in offered if any(truth[k][i] is False for i in primary[k])}
    accepted = {(k, i) for k, m in actions.items() for i in m}
    benefit = Counter(flow.tag(truth[k][i]) for k, i in accepted)
    new = accepted - {(k, i) for k, m in baseline.items() for i in m}
    papers = [pool[k, m] for k, m in actions.items()]
    return {
        "offered": len(offered),
        "selected": len(checked),
        "calls": 0 if policy.endswith("_manual") else len(checked),
        "review": len(waiting),
        "items": [benefit[label] for label in flow.CLASSES],
        "extra_papers": sorted({k for k, i in new}),
        "extra_unlabelled": sorted([[k, i] for k, i in new if truth[k][i] is None]),
        "risks": len(risky),
        "risks_hit": len(risky & checked),
        "random": chance(offered, risky, len(checked)),
        "passed": sum(cov.qualifies(x, "single") for x in papers),
        "visible": sum(x["single"] for x in papers),
    }


def summarize(clues):
    original = cov.check()
    pool = {(r["name"], tuple(r["move"])): r for r in original["records"]}
    trial = flow.check()
    truth, groups = flow.s.labels()
    names = sorted(groups["old"])
    need(set(names) == set(clues))
    data = flow.s.check()["reads"]
    checks = flow.e.check()["reads"]
    hist = {
        label: dict(
            Counter(
                clues[k][str(i)]
                for k in names
                for i, t in truth[k].items()
                if flow.tag(t) == label
            )
        )
        for label in flow.CLASSES
    }
    need([sum(v.values()) for v in hist.values()] == [17, 14, 12])
    out = []
    for i, known in enumerate(trial):
        primary = {k: data[i]["results"]["S"][k]["action"] for k in names}
        guard = {k: checks[i]["results"]["G"][k]["action"] for k in names}
        baseline = cov.automatic(known["guard"]["table"], names)
        rows = {}
        for a in RULES:
            result = count(a, primary, guard, clues, truth, pool, baseline)
            if a in ("scope", "guard"):
                old = known[a]["summary"]
                need(
                    route(a, primary, guard, clues)[2]
                    == cov.automatic(known[a]["table"], names)
                )
                need(
                    result["items"] == old["items"]["auto"]
                    and result["calls"] == old["added"]
                    and result["review"] == old["review_papers"]
                )
                need(
                    result["passed"]
                    == original["summary"]["trials"][i][a]["counts"]["eligible"][
                        "single"
                    ][1]
                )
            rows[a] = result
        out.append(rows)
    return {"clues": hist, "trials": out}


def recover(root):
    clues = extract(root)
    return {"signals": clues, "score": summarize(clues)}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and summarize(data["signals"]) == data["score"])
    return data


def historical_usage():
    """Sum old receipt sizes only. A rerun could have different cached-token counts."""
    data = check()
    old = flow.s.check()["reads"]
    usage = flow.h.get(flow.e.DOC)
    jobs = flow.e.trial.design()
    names = set(data["signals"])
    totals = []
    for i in (1, 2):
        sources = {
            k: usage[j]["usage"] for j, (k, a, r) in jobs.items() if a == "G" and r == i
        }
        need(sources.keys() == names)
        trial = {}
        for rule in ("guard", "literal", "expanded"):
            take = sorted(
                k
                for k in names
                if select(
                    old[i - 1]["results"]["S"][k]["action"], data["signals"][k], rule
                )
            )
            need(len(take) == data["score"]["trials"][i - 1][rule]["calls"])
            trial[rule] = [
                sum(x) for x in zip(*(sources[k] for k in take), strict=True)
            ]
        totals.append(trial)
    return totals
