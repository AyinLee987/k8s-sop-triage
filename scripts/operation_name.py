"""R407. Blind grouping and negative-control masks for visible operation names."""

import re
from collections import defaultdict
from itertools import permutations
from random import Random

from scripts import ticket_follow as old

t, h, need = old.t, old.h, old.need
DOC = old.DOC.with_name("OPERATION_NAME.json")
DIGEST = "126c34ee148cc5f3bc764d7b566f5cad3019b3ad291b73b79d055401bbcfea19"
FOLDER = "operation407"
SEED = 202701407


def grouping(rows):
    positions = defaultdict(list)
    for i, row in enumerate(rows, 1):
        positions[row[1]].append(i)
    find = {name for name in positions if name.startswith("find ts.")}
    repo = {name for name in positions if "Repository." in name}
    if not find and not repo:
        return None, {}
    kind = "both" if find and repo else "find" if find else "repository"
    targets = [name for name in positions if name in find | repo]
    other = [
        name
        for name in positions
        if name not in targets and not re.fullmatch(r"op_\d+", name)
    ]
    paired = []
    for name in targets:

        def distance(candidate, src=positions[name]):
            indices = positions[candidate]
            return (
                sum(abs(i - j) for i, j in zip(indices, src, strict=True)),
                indices[0],
            )

        options = [x for x in other if len(positions[name]) == len(positions[x])]
        if not options:
            return kind, {"X": targets}
        closest = min(options, key=distance)
        paired.append(closest)
        other.remove(closest)
    return kind, {"X": targets, "C": paired}


def mask(rows, names):
    occupied = {row[1] for row in rows}
    need(names and len(names) == len(set(names)) and set(names) <= occupied)
    ids = (
        f"op_{i}"
        for i in range(len(occupied) + len(names))
        if f"op_{i}" not in occupied
    )
    aliases = {v: next(ids) for v in names}
    masked = [[src, aliases.get(name, name), *other] for src, name, *other in rows]
    changed = [
        i for i, (a, b) in enumerate(zip(rows, masked, strict=True), 1) if a != b
    ]
    need(len({v[1] for v in masked}) == len(occupied))
    return masked, changed


def schedule(groups):
    rng = Random(SEED)
    keys = sorted(groups)
    rng.shuffle(keys)
    cycles = {"OX": list(permutations("OX")), "OXC": list(permutations("OXC"))}
    counts = defaultdict(int)
    jobs = []
    for k in keys:
        arms = "OXC" if "C" in groups[k]["ranks"] else "OX"
        options = cycles[arms]
        i = counts[arms] % len(options)
        if not i:
            rng.shuffle(options)
        jobs.extend([k, a] for a in options[i])
        counts[arms] += 1
    return t.base.session.layout.numbered(jobs)


def build(data, traces):
    names, pages = data["services"], data["pages"]
    groups, materials = {}, {}
    for k, v in sorted(traces.items()):
        if not v["eligible"]:
            continue
        rows = v["trace"]
        kind, changes = grouping(rows)
        if kind is None:
            continue
        original = t.prompt(names, pages[k], rows)
        materials[k, "O"] = original
        ranks = {}
        sizes = {}
        for a, target in changes.items():
            hidden, ids = mask(rows, target)
            ranks[a] = ids
            text = t.prompt(names, pages[k], hidden)
            sizes[a] = len(text) - len(original)
            materials[k, a] = text
        if "C" in ranks:
            need(
                len(ranks["C"]) == len(ranks["X"])
                and not set(ranks["C"]) & set(ranks["X"])
            )
        groups[k] = {"group": kind, "ranks": ranks, "chars_delta": sizes}
    jobs = schedule(groups)
    need(jobs)
    task = t.base.stage(names, jobs, {j: materials[k, a] for j, (k, a) in jobs.items()})
    return {
        "source": [t.prefix.DIGEST, old.traces.DIGEST, old.DIGEST],
        "seed": SEED,
        "version": t.base.VERSION,
        "names": names,
        "groups": groups,
        "ready": sum("C" in v["ranks"] for v in groups.values()) >= 5,
        "jobs": jobs,
        "seal": task.seal(),
    }, task


def prepare():
    plan, task = build(t.prefix.verified(), old.traces.verified())
    # Reconstruct only the original material, never an old service choice.
    prior = h.get(old.DOC)
    need(h.digest(prior) == old.DIGEST)
    pairs = {k for k, a in prior["jobs"].values() if a == "B"}
    need(set(plan["groups"]) <= pairs)
    return plan, task


def collect():
    return prepare()[0]


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan == collect())
    return plan


def play(root, run=False):
    plan, task = prepare()
    need(plan["ready"] and h.digest(plan) == DIGEST and plan == h.get(DOC))
    return {"input": DIGEST, "part": t.base.launch(plan, task, root / FOLDER, run)}
