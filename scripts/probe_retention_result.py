"""R356. Verify both reading points, earlier repeat controls and the cited evidence."""

from scripts import probe_retention as r
from scripts import probe_retention_score as score

h, need, p = r.h, r.need, r.p
DOC = r.DOC.with_name("PROBE_RETENTION.json")
DIGEST = "8e9032ece6a87f846ebebe0665804bbd5be5c5130a89647f1d0cc44b8995dabe"


def origin(name, n, case, early, full, probes):
    if n < p.PANEL:
        need(n in full[case]["usable"])
        return (
            "early" if n <= early[case]["kept"] else "added",
            full[case]["kinds"][n - 1],
        )
    row = probes[case]["rows"][n - p.PANEL]
    if row["service"] != name:
        return ("panel", "other_service")
    if row["status"] == "failed":
        return ("panel", "failure")
    return (
        "panel",
        "duration" if row["status"] == "ok" and row["slow"] is not None else "counts",
    )


def assemble(block):
    manifest = r.verified()
    first = r.old.verified()
    controls = r.s.selections(first["block"], r.s.verified())
    early = p.verified()
    truth = r.s.labels(early)
    probes = r.old.public()
    choices = r.selections(block, manifest)
    refs = {k: {} for k in early}
    for (k, code), value in p.intake.feedback.marks(block["part"]):
        if value is None:
            refs[k][code] = None
            continue
        refs[k][code] = [
            [name, n, *origin(name, n, k, early, manifest["full"], probes)]
            for name, n in value["refs"].items()
        ]
    for k, x in choices.items():
        x.update({a: controls[k][a] for a in ("C1", "C2")})
    return {
        "plan": r.DIGEST,
        "repeat": r.old.DIGEST,
        "block": block,
        "cost": r.old.usage.cost(block),
        "choices": choices,
        "refs": refs,
        "scores": score.evaluate(choices, truth),
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(assemble(data["block"])))
    return data


if __name__ == "__main__":
    data = verified()
    scores = data["scores"]
    print(data["cost"])
    for arm, counts in scores["arms"].items():
        print(
            arm,
            "exact",
            counts["exact"],
            "split",
            counts["disagree"],
            "empty",
            counts["empty"],
            "invalid",
            counts["invalid"],
        )
    for name, counts in scores["pairs"].items():
        print(
            name,
            {
                (cat, event): (counts[cat][event]["count"], counts[cat][event]["n"])
                for cat in ("network", "other", "extra")
                for event in ("lost", "found")
            },
        )
    print("advance", scores["advance"])
