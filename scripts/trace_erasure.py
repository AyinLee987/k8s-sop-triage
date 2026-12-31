"""R385. Replay a frozen handoff with controlled subsets of its original trace."""

from itertools import combinations
from random import Random

from scripts import held_choice_result as serial
from scripts import trace_duo_result as prev

p = prev.p
s, h, need = p.s, p.h, p.need
DOC = p.DOC.with_name("TRACE_ERASURE.json")
DIGEST = "19fb50386dc4d339a122aeae8312df660929ad88a57092857ba798374268cc6a"
FOLDER = "erase385"
SEED = 202612385
ARMS = "FDCPN"
DETAIL = "AB"


def distance(trace, targets, pair, names):
    nonclient = position = counts = increment = 0

    def delta(row):
        return round(row["after"]["p50_ms"] * 1000) - round(
            row["before"]["p50_ms"] * 1000
        )

    for i, j in zip(targets, pair, strict=True):
        wanted, other = trace[i - 1], trace[j - 1]
        nonclient += int(
            p.tables.mapping(other["operation"], names) == other["service"]
        )
        position += abs(i - j)
        counts += sum(
            abs(wanted[period]["requests"] - other[period]["requests"])
            for period in ("before", "after")
        )
        increment += abs(delta(wanted) - delta(other))
    return nonclient, position, counts, increment, pair


def subsets(trace, names, chosen):
    ids = [v["id"] for v in chosen]
    target = chosen[0]["target"]
    need(
        len(ids) == 2
        and ids[0] < ids[1] <= len(trace)
        and ids[0] > 0
        and target == chosen[1]["target"]
    )
    for v in chosen:
        raw = trace[v["id"] - 1]
        need(raw["service"] == v["source"] and p.op(raw["operation"]) == v["method"])
        need(p.tables.mapping(raw["operation"], names) == target)
    eligible = []
    full = list(range(1, len(trace) + 1))
    for i, row in enumerate(trace, 1):
        dest = p.tables.mapping(row["operation"], names)
        if (
            dest
            and dest != target
            and row["service"] != target
            and row["before"]
            and row["after"]
        ):
            eligible.append(i)
    variants = {
        "F": full,
        "D": [i for i in full if i not in ids],
        "P": ids,
        "N": [],
        "A": [i for i in full if i != ids[0]],
        "B": [i for i in full if i != ids[1]],
    }
    if len(eligible) >= 2:
        omitted = min(
            combinations(eligible, 2),
            key=lambda pair: distance(trace, ids, pair, names),
        )
        variants["C"] = [i for i in full if i not in omitted]
    return variants


def materials():
    evidence = prev.verified()["records"]
    choices = p.verified()
    pages = s.inputs()
    keys = sorted(
        k
        for k, r in evidence.items()
        if r["dispatch"] == "send"
        and r["supported"]
        and r["first"] != r["targets"]["duo"]
    )
    need(len(keys) == 9)
    return {
        k: subsets(pages[k]["trace"], pages[k]["services"], choices[k]["selected"])
        for k in keys
    }


def prepare(root):
    pages = s.inputs()
    initial, raw = s.play(s.stage(pages), root / s.FOLDER / "first", False)
    need(initial == s.verified()["first"])
    groups = materials()
    names = pages[next(iter(groups))]["services"]
    shape = s.schema(names, False)
    need(h.EXECUTOR == "gpt-6.2-sol")

    def make(detail):
        order = []
        for rep in (1, 2):
            entries = [
                [k, a, rep]
                for k, v in groups.items()
                for a in (DETAIL if detail else ARMS)
                if a in v
            ]
            Random(SEED + rep + 10 * int(detail)).shuffle(entries)
            order.extend(entries)
        jobs = s.layout.numbered(order)
        prompts = {}
        for j, (k, arm, _) in jobs.items():
            page = pages[k]
            rows = [page["trace"][i - 1] for i in groups[k][arm]]
            text = s.prompt({**page, "trace": rows}, raw[k,], "extra")
            need(text.count("展示最高的 20 组") == 1)
            prompts[j] = text.replace(
                "展示最高的 20 组", "所附内容取自变化分最高的 20 组，可能只展示部分记录"
            )
            h.safe(prompts[j])
        return s.layout.Stage(
            h.EXECUTOR, shape, jobs, prompts, lambda _, v: s.record(v, shape)
        )

    stages = [make(False), make(True)]
    return {
        "inputs": [s.DIGEST, p.DIGEST, prev.DIGEST],
        "groups": groups,
        "tasks": [{"jobs": v.jobs, "seal": v.seal()} for v in stages],
    }, stages


def collect(root):
    return prepare(root)[0]


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["groups"] == materials())
    return data


def run_stage(root, follow=None, run=False):
    plan, stages = prepare(root)
    need(plan == verified())
    second = follow is not None
    stage = stages[int(second)]
    if second:
        from scripts.trace_erasure_result import first_verified

        need(follow and follow == first_verified()["result"]["follow"])
    folder = root / FOLDER / ("detail" if second else "first")
    if run:
        folder.mkdir(parents=True, exist_ok=False)
    jobs = {j: key for j, key in stage.jobs.items() if not second or key[0] in follow}
    serial.s.lock(
        folder / "freeze.json",
        {"source": DIGEST, "seal": stage.seal(), "jobs": jobs},
        run,
    )
    outputs = {}
    for j in jobs:
        path = folder / j
        prompt = stage.prompts[j]
        if run:
            request = {
                "schema": stage.schema,
                "input": {"prompt": prompt, "model": stage.model, "effort": "high"},
            }
            serial.s.cli._run(path, request, h.arguments(path, stage.model, False))
        outcome = serial.s.audit.session(
            path,
            stage.model,
            stage.schema,
            prompt,
            lambda value, slot=j: stage.decode(slot, value),
        )
        outputs[j] = {
            name: outcome[name] for name in ("marks", "issue", "usage", "time")
        }
    serial.s.lock(folder / "summary.json", outputs, run)
    return {"source": DIGEST, "detail": second, "records": outputs}
