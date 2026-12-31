"""Seal the public handoff and both review prompts before any review starts."""

from scripts import early_owner as t

h, need = t.h, t.need
DOC = t.DOC.with_name("EARLY_OWNER_FIRST.json")
DIGEST = "d1b4d994780f6c190d3b055645274b6a2f2d8c579d574f7e26d51fd036870bba"


def checked(info, lock):
    return t.mark(info, lock["usable"])["entries"]


def verified():
    plan = t.verified()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["input"] == t.DIGEST)
    need(plan["jobs"].keys() == data["first"].keys())
    expected = set()
    for key, (scene, _, rep) in plan["jobs"].items():
        row = data["first"][key]
        if row["issue"]:
            need(row["marks"] is None)
            continue
        checked(row["marks"], plan["meta"][scene])
        for arm in "AB":
            expected.add((scene, arm, rep))
    need(
        len(expected) == len(data["jobs"])
        and expected == set(map(tuple, data["jobs"].values()))
    )
    need(data["seal"]["model"] == h.EXECUTOR and data["seal"]["effort"] == "high")
    return data


def reviews(root, run=False):
    data, follow = t.initial(root)
    need(data == verified())
    rows = t.play(root / t.FOLDER / "review", follow, run)
    return {"first": DIGEST, "reviews": rows}
