"""Validate signup and dispatch changes without consulting the incident key."""

from scripts import dispatch_intake as d
from triage import dispatch_delta as delta

h, need, task = d.h, d.need, d.task
DOC = d.DOC.with_name("DISPATCH_FIRST.json")
DIGEST = "5e314b48255e7daca44c728260e560c235a82bf6e11481c1f7fa2b43389890c7"


def originals(plan, first):
    need(first["input"] == d.DIGEST and first["first"].keys() == plan["jobs"].keys())
    before = {}
    for j, (s, _, i) in plan["jobs"].items():
        row = first["first"][j]
        if row["issue"]:
            need(row["marks"] is None)
            continue
        entries = task.mark(row["marks"], plan["meta"][s]["usable"])["entries"]
        need((s, i) not in before)
        before[s, i] = entries
    paired = {(s, a, i) for s, i in before for a in ("A", "B")}
    need(
        len(first["jobs"]) == len(paired)
        and set(map(tuple, first["jobs"].values())) == paired
    )
    need(first["seal"]["shape"] == h.digest(task.REVIEW))
    return before


def verified():
    lock = h.get(DOC)
    need(h.digest(lock) == DIGEST)
    originals(d.verified(), lock)
    return lock


def forecast(plan, first, results):
    before = originals(plan, first)
    need(results.keys() == first["jobs"].keys())
    checks = {}
    for key, (s, a, i) in first["jobs"].items():
        row = results[key]
        if row["issue"]:
            need(row["marks"] is None)
            checks[key] = None
            continue
        original = before[s, i]
        available = plan["meta"][s]
        pages = available["usable"] + (available["add"] if a == "B" else [])
        now = task.mark(row["marks"], pages, original)
        checks[key] = delta.compare(original, now["entries"], now["retract"])
    return checks


def collect(root, run=False):
    first, stage = d.initial(root)
    need(first == verified())
    block = task.play(root / d.FOLDER / "review", stage, run)
    return {
        "first": DIGEST,
        "reviews": block,
        "changes": forecast(d.verified(), first, block),
    }


def development():
    from scripts import early_owner_result as base
    from scripts import early_owner_review as old

    init = old.verified()
    history = h.get(base.DOC)
    need(h.digest(history) == base.DIGEST)
    before = {
        (s, i): init["first"][j]["marks"]["entries"]
        for j, (s, _, i) in task.verified()["jobs"].items()
        if not init["first"][j]["issue"]
    }
    return {
        (s, i, a): delta.compare(before[s, i], v["entries"], v["retract"])
        for j, (s, a, i) in init["jobs"].items()
        if (v := history["reviews"][j]["marks"]) is not None
    }
