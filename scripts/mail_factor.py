"""R367. Remove observation channels from the same sealed email incident."""

import json
from random import Random

from scripts import skip_live_input as source
from scripts import skip_live_result as prior

s, h, need = source.sessions, source.h, source.need
q = s.q
DOC = source.DOC.with_name("MAIL_FACTOR_PLAN.json")
DIGEST = "080784cbfb648c0eca9f8044f2d830fe66321e4d03af18c896a1e9a08cdb785e"
FOLDER = "mail367"
CASE = "FV07"
ORIGINAL = "3432ee5657f8fc77fb7001003f3651ce682b1995681015983f8ac28602d8f7e3"
ARMS = ("A", "B", "P", "T", "G")
SEED = 202612367
TCP = "独立TCP建连"
BASE = ("service", "container")
EVIDENCE = (59, 61, 63, 65, 67, 129, 130)


def packet(whole, arm):
    # A deliberately has no legend. B, P, T and G are a 2x2 contrast.
    need(arm in ARMS)
    if arm == "A":
        return None
    probes = arm in ("P", "G")
    links = arm in ("T", "G")
    result = {k: v for k, v in whole.items() if k == "说明" or (probes and k != "rows")}
    result["rows"] = {
        i: {
            k: v for k, v in row.items() if k in BASE or (links if k == TCP else probes)
        }
        for i, row in whole["rows"].items()
    }
    return result


def arguments(paper):
    original = s.old.prompt(paper, "G")
    obj = json.loads(original.removeprefix(q.REQUEST))
    need(obj["原稿"] == paper["answer"] and obj["原工单"] == paper["ticket"])
    whole = obj["附表"]
    need(
        len(whole["rows"]) == 16
        and sum(TCP in row for row in whole["rows"].values()) == 9
    )
    need(whole["rows"]["E07"]["service"] == "emailservice")
    args = {}
    for arm in ARMS:
        text = q.REQUEST + "\n" + h.encode({**obj, "附表": packet(whole, arm)})
        h.safe(text)
        args[arm] = text
    need(original == args["G"] and args["A"] == q.prompt(paper, "A"))
    need(len(set(args.values())) == len(ARMS))
    return args


def location(answer, quote):
    """Literal unique quotes only. A correct time observation may still be misused."""
    result = {"lines": None, "section": False, "exact": False}
    if not quote.strip():
        return result
    start = answer.find(quote)
    if start < 0 or answer.find(quote, start + 1) >= 0:
        return result
    stop = start + len(quote)
    rows = answer.split("\n")
    first = 1 + answer.count("\n", 0, start)
    last = 1 + answer.count("\n", 0, stop - 1)

    def overlap(line):
        left = sum(len(x) + 1 for x in rows[: line - 1])
        a = max(start, left)
        b = min(stop, left + len(rows[line - 1]))
        return answer[a:b].strip() if a < b else ""

    # Exclude the JSON key and punctuation from the evidence length.
    why = overlap(130)
    reason = rows[129].split('"why": "', 1)[1].rsplit('"', 1)[0]
    left = answer.index(reason)
    need(answer.count(reason) == 1)
    excerpt = answer[max(start, left) : min(stop, left + len(reason))].strip()
    return {
        "lines": [first, last],
        "section": bool(overlap(67)),
        "exact": "emailservice" in overlap(129) or bool(why and len(excerpt) >= 12),
    }


def matched(paper, arm, record):
    baseline = q.inspect(paper, "A" if arm == "A" else "C", record)
    return {**baseline, **location(paper["answer"], record["quote"])}


def order(keys, seed):
    entries = sorted(keys)
    rng = Random(seed)
    return q.t.numbered(
        [[*job, i] for i in (1, 2) for job in rng.sample(entries, len(entries))]
    )


def stage(paper):
    texts = arguments(paper)
    jobs = order([(a,) for a in ARMS], SEED)
    return q.t.Stage(
        h.EXECUTOR,
        q.SHAPE,
        jobs,
        {j: texts[a] for j, (a, _) in jobs.items()},
        lambda j, v: matched(paper, jobs[j][0], v),
    )


def simple(connections):
    return sorted(
        k
        for k, v in connections["incident"].items()
        if v["slow"] >= 10 and connections["healthy"][k]["fast"] >= 10
    )


def freeze(paper):
    a = paper["answer"]
    need(h.digest(a) == ORIGINAL)
    lines = a.split("\n")
    need(len(lines) == 150 and "emailservice" in lines[128] and "0.3 ms" in lines[129])
    need("checkout" in lines[66] and "unknown" in lines[66])
    task = stage(paper)
    args = arguments(paper)
    return {
        "source": source.DIGEST,
        "previous": prior.DIGEST,
        "original": ORIGINAL,
        "case": CASE,
        "rules": s.rules(),
        "line_digests": {str(i): h.digest(lines[i - 1]) for i in EVIDENCE},
        "simple": simple(paper["connections"]),
        "order": task.jobs,
        "seal": task.seal(),
        "prompts": {
            k: {"chars": len(v), "digest": h.digest(v)} for k, v in args.items()
        },
    }


def intake(root):
    plan = source.verified()
    prior.verified()
    papers = s.audit.complete(root / s.audit.FOLDER)
    need(plan == s.freeze(papers))
    need(all(plan["cases"][k]["eligible"] for k in s.CASES))
    return papers[CASE]


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST)
    need(
        plan["case"] == CASE
        and plan["original"] == ORIGINAL
        and plan["rules"] == s.rules()
    )
    need(plan["order"] == order([(a,) for a in ARMS], SEED))
    need(plan["source"] == source.DIGEST and plan["previous"] == prior.DIGEST)
    prior.verified()
    need(plan["simple"] == simple(source.verified()["cases"][CASE]["connections"]))
    need(plan["seal"]["model"] == h.EXECUTOR and plan["seal"]["effort"] == "high")
    return plan


def bound(root):
    size = sum(x.stat().st_size for x in (root / FOLDER).rglob("*") if x.is_file())
    need(size < 256 * 1024**2)
    return size


def reviews(root, *, run=False):
    bound(root)
    p = intake(root)
    need(freeze(p) == verified())
    raw, rows = s.play(stage(p), root / FOLDER / "reviews", run)
    bound(root)
    return p, raw, rows
