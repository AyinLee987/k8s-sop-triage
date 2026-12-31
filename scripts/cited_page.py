"""R357. Test the incremental value of a whole cited receipt, including its service name."""

import json
from random import Random

from scripts import probe_retention_result as previous

r, h, p, need = previous.r, previous.h, previous.p, previous.need
DOC = r.DOC.with_name("CITED_PAGE_PLAN.json")
DIGEST = "5894c7b7affc5ce4f481a0c087dad4052f125b803882f8e3de24fde51643ffb5"
SEED = 202612357
FOLDER = "cited357"
TARGET = {"FL01": "currencyservice", "FL09": "productcatalogservice"}
CITED = {"FL01": 13, "FL09": 14}
ARMS = {"base": "EL", "test": "ABCD"}


def schedule():
    rng = Random(SEED)
    out = {}
    for stage, names in ARMS.items():
        arms = {k: rng.sample(names, len(names)) for k in TARGET}
        rows = []
        for i in range(4):
            for k in rng.sample(list(TARGET), len(TARGET)):
                a = arms[k]
                n = i % len(a)
                rows.extend([[k, arm + str(i + 1)] for arm in a[n:] + a[:n]])
        out[stage] = p.intake.layout.numbered(rows)
    return out


def render(rows, cut, source, control):
    need(cut < min(source, control) and source != control)
    need([x["号"] for x in rows] == list(range(1, len(rows) + 1)))
    need(max(source, control) <= len(rows))
    return {
        "E": rows[:cut],
        "L": rows,
        "A": rows[:cut] + [rows[source - 1]],
        "B": rows[:cut] + [rows[control - 1]],
        "C": [x for x in rows if x["号"] != source],
        "D": [x for x in rows if x["号"] != control],
    }


def sizes(row):
    return sum(len(x) for x in row["回包"])


def shared(rows, n):
    others = [x for x in rows if x["号"] != n]
    lines = {
        line
        for part in rows[n - 1]["回包"]
        for line in part.splitlines()
        if len(line) > 60
    }
    return {
        str(x["号"]): len(matches)
        for x in others
        if (
            matches := lines.intersection(
                line for part in x["回包"] for line in part.splitlines()
            )
        )
    }


def control_for(source, candidates):
    def key(row):
        role = (
            2
            if source["service"] != row["service"]
            else int(row["containers"] != source["containers"])
        )
        return role, abs(source["chars"] - row["chars"]), row["n"]

    need(bool(candidates))
    row = min(candidates, key=key)
    return row, key(row)[0]


def pages_on_disk(root, plan):
    sets = {}
    texts = {}
    for j, (k, code) in plan["jobs"].items():
        item = h.get(root / r.FOLDER / "read" / j / "input.json")
        need(item["model"] == h.EXECUTOR and item["effort"] == "high")
        text = item["prompt"]
        texts[j] = text
        if k in TARGET:
            old = sets.setdefault(k, {}).setdefault(code[0], text)
            need(old == text)
    need(h.digest([plan["jobs"], texts]) == plan["seal"]["sign"])
    return sets


def identify(folder, rows):
    replies = p.s.audit.audit.prior.r.read_numbered(folder / "observed")
    live = [row for row in rows if row["状态"] != "failed"]
    for obs, page in zip(replies, live, strict=True):
        need(obs["sha"] == p.s.audit.audit.log.checksum(obs["data"]))
        need(obs["args"]["command"].split()[0] == page["工具"])
    [pods] = [x["data"] for x in replies if x["args"]["command"] == "pods"]
    lookup = {
        x["metadata"]["name"]: [c["name"] for c in x["spec"]["containers"]]
        for x in map(json.loads, pods.splitlines())
    }
    out = {}
    for obs, page in zip(replies, live, strict=True):
        if page["工具"] != "logs" or page["状态"] != "returned":
            continue
        _, pod, *options = obs["args"]["command"].split()
        service = pod.rsplit("-", 2)[0]
        names = lookup[pod]
        need(len(options) <= 1 and set(options) <= set(names))
        need(json.loads(page["参数"])["command"].split()[1].startswith(service + "-"))
        n = page["号"]
        out[n] = {
            "n": n,
            "service": service,
            "containers": options or names,
            "chars": sizes(page),
        }
    return out


def inputs(root):
    data = previous.verified()
    plan = r.verified()
    early = p.verified()
    cache = pages_on_disk(root, plan)
    group = root / "isolated287"
    seats = {
        m["case"]: group / "seats" / m["seats"]["A"]
        for m in p.s.base.audit.receipt(group)
    }
    cases = {}
    work = {}
    for k, service in TARGET.items():
        need(r.s.labels(early)[k].keys() == {service})
        n = CITED[k]
        for i in "12":
            need(
                data["choices"][k]["E" + i] == []
                and data["refs"][k]["L" + i] == [[service, n, "added", "logs"]]
            )
        packet = json.loads(cache[k]["L"].rsplit("\n", 1)[-1])
        rows = packet["查询"]
        full = plan["full"][k]
        cut = early[k]["kept"]
        records = identify(seats[k], rows)
        src = records[n]
        need(src["service"] == service and src["containers"] == ["server"])
        ctrl, grade = control_for(
            src, [a for num, a in records.items() if num > cut and num != n]
        )
        c = ctrl["n"]
        variants = render(rows, cut, n, c)
        indicators = (
            "extra latency",
            "290ms",
            "conversion request successful",
            "nr_throttled",
            "cpu.stat",
        )
        marker = {
            word: [x["号"] for x in rows if any(word in y for y in x["回包"])]
            for word in indicators
        }
        cases[k] = {
            "cited": src,
            "control": ctrl,
            "grade": grade,
            "shared_cited": shared(rows, n),
            "shared_control": shared(rows, c),
            "markers": marker,
            "usable": {},
        }
        for arm, selection in variants.items():
            paper = {
                "intro": packet["工单"],
                "logs": selection,
                "panel": {"C": packet["附表"]},
            }
            text = r.s.prompt(paper, "C")
            if arm in "EL":
                need(text == cache[k][arm])
            work[k, arm] = text
            cases[k]["usable"][arm] = r.s.usable(
                {**full, "usable": p.inp.choices(selection)}, "C"
            )
    return cases, work


def prepare(root):
    cases, work = inputs(root)
    jobs = schedule()
    tasks = {}

    def task(group):
        def check(j, result):
            k, code = group[j]
            return p.intake.mark(result, cases[k]["usable"][code[0]])

        texts = {j: work[k, code[0]] for j, (k, code) in group.items()}
        return p.intake.layout.Stage(h.EXECUTOR, p.intake.SHAPE, group, texts, check)

    tasks = {stage: task(group) for stage, group in jobs.items()}
    return {
        "previous": previous.DIGEST,
        "seed": SEED,
        "version": r.s.engine.VERSION,
        "jobs": jobs,
        "cases": cases,
        "seals": {a: t.seal() for a, t in tasks.items()},
    }, tasks


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan["previous"] == previous.DIGEST)
    need(
        plan["version"] == r.s.engine.VERSION
        and plan["jobs"] == schedule()
        and plan["seed"] == SEED
    )
    for seal in plan["seals"].values():
        need(seal["model"] == h.EXECUTOR == "gpt-6.2-sol" and seal["effort"] == "high")
    return plan


def read_choices(block, stage, plan):
    pages = {
        k: {"data": {"usable": row["usable"]["L"]}} for k, row in plan["cases"].items()
    }
    values = p.intake.values(
        block, plan["jobs"][stage], plan["seals"][stage], pages, "data"
    )
    for (k, code), value in p.intake.feedback.marks(block["part"]):
        if value is not None:
            need(
                set(value["refs"].values()) <= set(plan["cases"][k]["usable"][code[0]])
            )
    return values


def execute(root, stage, *, run=False):
    parent = root / FOLDER
    folder = parent / stage
    need(not run or not folder.exists())
    plan, tasks = prepare(root)
    need(plan == verified())
    if stage == "test":
        from scripts import cited_page_score as score

        base, _ = p.intake.run.read(tasks["base"], parent / "base", False)
        need(score.evaluate(read_choices(base, "base", plan), TARGET)["proceed"])
    block, _ = p.intake.run.read(tasks[stage], folder, run)
    read_choices(block, stage, plan)
    need(sum(x.stat().st_size for x in parent.rglob("*") if x.is_file()) < 64 * 1024**2)
    return block
