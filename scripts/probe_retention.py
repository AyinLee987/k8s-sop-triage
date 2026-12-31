"""R356. Append only the later read-only queries. Preserve R352's early input exactly."""

from random import Random

from scripts import liveness_result as old

s, p, h, need = old.sessions, old.p, old.h, old.need
DOC = p.DOC.with_name("PROBE_RETENTION_PLAN.json")
DIGEST = "67db4dcdc167c000669e7dd8f35a3db1431d7d26d62a38657dfddf9c48245b94"
SEED = 202612356
FOLDER = "retention356"


def order(keys):
    rng = Random(SEED)
    keys = sorted(keys)
    rng.shuffle(keys)
    first = {k: ("EL" if n % 2 == 0 else "LE") for n, k in enumerate(keys)}
    rows = []
    for rep in "12":
        rng.shuffle(keys)
        for k in keys:
            arms = first[k] if rep == "1" else first[k][::-1]
            rows.extend([[k, a + rep] for a in arms])
    return p.intake.layout.numbered(rows)


def match(row, full, paper):
    n = row["kept"]
    logs = paper["logs"]
    need(n < len(logs) == full["total"] == full["kept"] == row["total"] < p.PANEL)
    need([v["号"] for v in logs] == list(range(1, len(logs) + 1)))
    prefix = logs[:n]
    need(row["delivered"] == h.digest([paper["intro"], prefix]))
    need(row["usable"] == p.inp.choices(prefix))
    need(full["delivered"] == h.digest([paper["intro"], logs]))
    need(full["usable"] == p.inp.choices(logs))
    need(
        row["kinds"] == full["kinds"][:n] and full["kinds"] == [v["工具"] for v in logs]
    )
    for k in (
        "available",
        "probe",
        "rows",
        "rules",
        "opened_after_ms",
        "offsets",
        "break_ms",
    ):
        need(row[k] == full[k])
    return {**paper, "logs": prefix}


def prepare(root):
    early = p.verified()
    original = s.verified()
    full, papers = p.collect(root, complete=True)
    need(early.keys() == full.keys() == papers.keys())
    short = {k: match(early[k], full[k], papers[k]) for k in early}
    previous = {
        j: s.prompt(short[k], code[0]) for j, (k, code) in original["jobs"].items()
    }
    need(h.digest([original["jobs"], previous]) == original["seal"]["sign"])
    c = {k: previous[j] for j, (k, code) in original["jobs"].items() if code == "C1"}
    jobs = order(early)
    prompts = {
        j: s.prompt((short if code[0] == "E" else papers)[k], "C")
        for j, (k, code) in jobs.items()
    }
    for j, (k, code) in jobs.items():
        if code[0] == "E":
            need(prompts[j].encode("utf-8") == c[k].encode("utf-8"))

    def inspect(j, result):
        k, code = jobs[j]
        return p.intake.mark(
            result, s.usable((early if code[0] == "E" else full)[k], "C")
        )

    task = p.intake.layout.Stage(h.EXECUTOR, p.intake.SHAPE, jobs, prompts, inspect)
    need(
        len(prompts) == 44
        and task.seal()["model"] == original["seal"]["model"] == "gpt-6.2-sol"
    )
    return {
        "previous": old.DIGEST,
        "seed": SEED,
        "version": s.engine.VERSION,
        "full": full,
        "jobs": jobs,
        "seal": task.seal(),
        "sizes": {j: len(text) for j, text in prompts.items()},
        "early_sign": original["seal"]["sign"],
    }, task


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST)
    earlier = s.verified()
    need(
        plan["previous"] == old.DIGEST and plan["early_sign"] == earlier["seal"]["sign"]
    )
    need(
        plan["seed"] == SEED
        and plan["version"] == s.engine.VERSION
        and plan["jobs"] == order(p.verified())
    )
    need(
        all(plan["seal"][k] == earlier["seal"][k] for k in ("shape", "model", "effort"))
    )
    need(plan["full"].keys() == p.verified().keys())
    return plan


def execute(root, *, run=False):
    folder = root / FOLDER
    need(not run or not folder.exists())
    plan, task = prepare(root)
    need(plan == verified())
    block, _ = p.intake.run.read(task, folder / "read", run)
    size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
    need(size < 64 * 1024**2)
    return block


def selections(block, plan):
    early = p.verified()
    full = plan["full"]
    pages = {k: {"read": {"usable": s.usable(v, "C")}} for k, v in full.items()}
    values = p.intake.values(block, plan["jobs"], plan["seal"], pages, "read")
    for (k, code), value in p.intake.feedback.marks(block["part"]):
        if value is not None:
            need(
                set(value["refs"].values())
                <= set(s.usable((early if code[0] == "E" else full)[k], "C"))
            )
    return values
