"""R200. Pair each edit with its own reference. Share only identical inputs."""

from random import Random

from scripts import history_edits as edits

h, require = edits.h, edits.require


def plan(eligible, cues, actions):
    jobs = edits.design(eligible, cues)
    require(actions.keys() == jobs.keys())
    rows = {}
    for k, (s, a, r) in jobs.items():
        v = actions[k]
        require(v == edits.inspect(eligible[s], {"move": v}))
        rows[s, a, r] = v
    out = {}
    for s, ids in sorted(eligible.items()):
        direct = edits.numbers(cues[s])
        require(set(direct) <= set(ids))
        variants = {"O": [], "E": direct}
        for r in (1, 2):
            for a in "ABCD":
                name = a + str(r)
                variants[name] = rows[s, edits.canonical(a, cues[s]), r] if ids else []
        out[s] = variants
    return out


def variants(routes):
    return {s: sorted(set(map(tuple, arms.values()))) for s, arms in routes.items()}


def design(routes):
    rng = Random(edits.SEED)
    items = []
    for r in (1, 2):
        batch = [
            [s, list(move), r] for s, vs in variants(routes).items() for move in vs
        ]
        rng.shuffle(batch)
        items.extend(batch)
    return {f"{i:03}": v for i, v in enumerate(items, 1)}


def generate(papers, routes, cases):
    from scripts import history_regrade

    require(papers.keys() == routes.keys() == cases.keys())
    jobs = design(routes)
    seen = set()
    prompts = {}
    for k, (s, move, r) in jobs.items():
        answer = edits.materialize(papers[s], move)
        require((s, r, answer) not in seen)
        seen.add((s, r, answer))
        prompts[k] = history_regrade.prompt(cases[s], answer)
    return jobs, prompts


def grading_lanes(lab):
    screen = edits.prior.first.screen
    ordered = screen.design(screen.archive(lab))
    return {k: v[0] for k, v in list(ordered.items())[:36]}
