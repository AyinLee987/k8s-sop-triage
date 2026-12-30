"""R322. Choose an entire candidate using only structured reports and measured signals."""

from scripts import probe_candidates as probes
from scripts import routing_archive as records
from scripts import selective_probe_score as sol

h, need = records.h, records.need
base, timing, jitter = records.source, records.timing, records.jitter
POLICIES = ("keep", "all", "agree", "P", "M", "V", "T")
STUDIES = {"287": base, "313": sol, "316": timing, "318": jitter}
INPUTS = {k: mod.DIGEST for k, mod in STUDIES.items()} | {
    "313-input": sol.LOCK_DIGEST,
    "316-input": timing.INPUT,
    "318-input": jitter.INPUT,
}
ORIGINAL = ("original", 1)
CHOICES = "bade291e59bbc04bcb5b55e4b87c9edfa2d1c3893a305d3fb5d1cbe2eefab119"


def mapping(rows):
    if not rows:
        return None
    out = {}
    for names, _, kind in rows:
        if (
            len(names) != 1
            or names[0] not in base.SERVICES
            or names[0] in out
            or kind not in base.KINDS
        ):
            return None
        out[names[0]] = kind
    return out


def decide(old, new, sibling, targets, direction):
    """Neither the case identifier nor any votes are accepted at this boundary."""
    anchor, proposed = mapping(old), mapping(new)
    keep = {p: False for p in POLICIES}
    # all is the unconditional comparator; a missing report gets no vote.
    keep["all"] = new is not None
    if anchor is None or proposed is None:
        return keep
    keep["agree"] = proposed == mapping(sibling)
    lost = {s for s, m in anchor.items() if m != "unknown" and proposed.get(s) != m}
    keep["P"] = not lost
    if len(targets) != 1:
        need(direction is None)
        return keep
    (target,) = targets
    kind = proposed.get(target)
    if kind is None or kind == "unknown":
        return keep
    keep["M"] = keep["P"]
    need(direction in (None, "app", "network"))
    if direction is None or kind == direction:
        keep["V"] = keep["M"]
        replace = (
            direction is not None
            and lost == {target}
            and {kind, anchor[target]} == {"network", "app"}
        )
        keep["T"] = keep["V"] or replace
    return keep


def sources():
    """Check identities without using the votes before choices are fixed."""
    for era, study in STUDIES.items():
        archive = h.get(study.DOC)
        need(h.digest(archive) == INPUTS[era])
        lock = None
        if study is base:
            data = archive
            expected = base.q.CASES
            scenes = data["cases"]
            field, key = "claims", "task"
        else:
            lock = h.get(study.LOCK)
            need(h.digest(lock) == INPUTS[era + "-input"])
            need(archive["input_digest" if study is sol else "input"] == h.digest(lock))
            expected = study.trial.CASES if study is timing else study.CASES
            scenes = lock["observations"]
            data = archive["data"]
            field, key = ("reports" if study is sol else "labels"), "job"
        need(set(scenes) == set(expected))
        roots = {tuple(row[key]): row["roots"] for row in data[field]}
        need(len(roots) == len(data[field]))
        yield era, scenes, roots, lock, data


def project(era, case, item, labels, lock, arm):
    rows = item["probe"]["rows"]
    base.check_rows(rows)
    targets = probes.choose(rows, "slow")
    side = None
    if era == "318":
        route = jitter.audit.route(targets, item["connections"])
        need(route == item["simple"])
        side = jitter.signal(item)
    actual = lock["mapping"][case].get(arm) if era in ("316", "318") else arm
    old = labels[case, *ORIGINAL]
    if actual is None:
        revisions = [None, None]
    else:
        revisions = [labels[case, actual, i] for i in (1, 2)]
        need(all(r is not None for r in revisions))
    picked = [
        decide(old, x, revisions[1 - i], targets, side) for i, x in enumerate(revisions)
    ]
    return {
        "arm": arm,
        "actual": actual,
        "targets": targets,
        "tcp": side,
        "take": {p: [row[p] for row in picked] for p in POLICIES},
    }


def select():
    batches = {"G": {}, "F": {}}
    for era, items, labels, lock, _ in sources():
        for case, item in items.items():
            key = era + "-" + case
            for panel, batch in batches.items():
                arm = panel if era == "318" else "F" if era == "316" else "C"
                batch[key] = project(era, case, item, labels, lock, arm)
    for panel, batch in batches.items():
        need(len(batch) == 19)
        need(
            sum(x["actual"] is not None for x in batch.values()) == 18 + (panel == "F")
        )
    need(h.digest(batches) == CHOICES)
    return batches
