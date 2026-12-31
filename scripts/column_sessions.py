"""R348. Bind four independently ordered handoff variants to the same early evidence."""

from collections import Counter
from random import Random

from scripts import column_pages as cols
from scripts import relay_sessions as intake

v, h, need, inp = cols.source, cols.h, cols.need, cols.inp
DOC = cols.DOC.with_name("COLUMN_PLAN.json")
DIGEST = "9dda7468024f9761418742fee7a7080027498c44d8c10eff720821655979f01f"
FOLDER = "column348"
SEED = 202612348
ARMS = "ABCD"


def allocate(keys):
    keys = sorted(keys)
    need(len(keys) == len(set(keys)) == 42)
    rng = Random(SEED)
    rng.shuffle(keys)
    orders = {}
    for start in range(0, len(keys), 4):
        cycle = rng.sample(ARMS, 4)
        for i, k in enumerate(keys[start : start + 4]):
            orders[k] = cycle[i:] + cycle[:i]
    jobs = {}
    for repeat in "12":
        rng.shuffle(keys)
        for k in keys:
            seq = orders[k] if repeat == "1" else orders[k][::-1]
            for a in seq:
                jobs[f"{len(jobs) + 1:03d}"] = [k, a + repeat]
    return jobs


def format_columns(body, edited, query, selected, meta):
    lines, rows = cols.make_lines(body, edited, query, selected)
    out = {"A": inp.shorten(body), "B": inp.shorten(edited)}
    need(sum(map(len, out["A"])) == meta["budget"] and len(body) == len(edited))
    for mode in ("C", "D"):
        shown, n = cols.pack(cols.HEADER, lines[mode], meta["budget"])
        need(n == len(rows) and h.digest(shown) == meta["digest"][mode])
        out[mode] = [shown]
    need(len(out["C"][0]) == len(out["D"][0]))
    for c, d in zip(lines["C"], lines["D"], strict=True):
        if c == "?":
            need(c == d)
        else:
            need(cols.parse(c)[1] == cols.parse(d)[1])
    return out


def paper(raw, ref, meta, frozen, table):
    intro, early, _, cut, _ = inp.pages(raw)
    need(
        cut == 8 and cut == table["cut"] and h.digest(early) == meta["early"]["digest"]
    )
    plans = {p["issued"]: p for p in table["pages"]}
    replacements = {}
    kinds = {}

    def version(issued, body, edited, query, selected):
        replacements[issued] = format_columns(
            body, edited, query, selected, plans[issued]
        )
        kinds[issued] = "rs"

    def metric(issued, plain, shared):
        replacements[issued] = {"A": plain, "B": shared, "C": plain, "D": shared}
        kinds[issued] = "metrics"

    replay = v.capture(raw, ref, meta, visit_versions=version, visit_metric=metric)
    need(replay == frozen)
    need(
        [[i, h.digest(x["A"]), h.digest(x["B"])] for i, x in replacements.items()]
        == frozen["sign"]
    )
    papers = {a: [] for a in ARMS}
    changed = {a: [] for a in ARMS}
    tracked = {}
    for row in early:
        i = row["号"]
        if i in replacements:
            need(replacements[i]["A"] == row["回包"])
            tracked[str(i)] = kinds[i]
        for a in ARMS:
            updated = replacements[i][a] if i in replacements else row["回包"]
            if updated != row["回包"]:
                changed[a].append(i)
            papers[a].append({**row, "回包": updated})
    need(papers["A"] == early)
    prompts = {}
    for a, rows in papers.items():
        need(inp.choices(rows) == meta["early"]["usable"])
        prompts[a] = intake.prompt({"工单": intro, "early": rows}, "early", None)
    return prompts, {
        "tools": tracked,
        "changed": changed,
        "sizes": {a: len(t) for a, t in prompts.items()},
        "digest": {a: h.digest(t) for a, t in prompts.items()},
    }


def start():
    old = intake.verified()
    ref = v.q.verified()
    frozen = v.verified()
    table = cols.verified()
    jobs = allocate(ref)
    material = {}
    manifest = {}
    for _, group in v.q.priority.inputs():
        for k, raw in group:
            need(k not in material)
            material[k], manifest[k] = paper(
                raw, ref[k], old["pages"][k], frozen[k], table[k]
            )
    need(ref.keys() == material.keys() == old["pages"].keys())
    first = {j: material[k]["A"] for j, (k, _) in old["first"].items()}
    need(h.digest([old["first"], first]) == old["seal"]["sign"])

    def inspect(j, result):
        return intake.mark(result, old["pages"][jobs[j][0]]["early"]["usable"])

    prompts = {j: material[k][a[0]] for j, (k, a) in jobs.items()}
    task = intake.layout.Stage(h.EXECUTOR, intake.SHAPE, jobs, prompts, inspect)
    need(h.EXECUTOR == "gpt-6.2-sol")
    return {
        "relay": intake.DIGEST,
        "columns": cols.DIGEST,
        "version": intake.run.engine.VERSION,
        "seed": SEED,
        "jobs": jobs,
        "seal": task.seal(),
        "cases": dict(sorted(manifest.items())),
    }, task


def verified():
    plan = h.get(DOC)
    old = intake.verified()
    need(
        h.digest(plan) == DIGEST
        and plan["relay"] == intake.DIGEST
        and plan["columns"] == cols.DIGEST
    )
    need(plan["seed"] == SEED and plan["version"] == intake.run.engine.VERSION)
    need(
        plan["cases"].keys() == old["pages"].keys()
        and plan["jobs"] == allocate(old["pages"])
    )
    for field in ("shape", "model", "effort"):
        need(plan["seal"][field] == old["seal"][field])
    return plan


def execute(root, *, run=False):
    folder = root / FOLDER / "early"
    need(not run or not folder.exists())
    plan, task = start()
    need(verified() == plan)
    block, _ = intake.run.read(task, folder, run)
    return block


def values(block, plan):
    return intake.values(
        block, plan["jobs"], plan["seal"], intake.verified()["pages"], "early"
    )


if __name__ == "__main__":
    plan = verified()
    print(len(plan["jobs"]), plan["seal"])
    print(Counter(t for p in plan["cases"].values() for t in p["tools"].values()))
    for a in ARMS:
        print(
            a,
            sum(bool(p["changed"][a]) for p in plan["cases"].values()),
            sum(p["sizes"][a] for p in plan["cases"].values()),
        )
