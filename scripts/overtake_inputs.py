"""R319. Recover relative timings and line order from the frozen first frontend page."""

from __future__ import annotations

from scripts import cadence_inputs as records
from scripts import jitter_delays, jitter_score

h, need = records.h, records.need
NS_PER_MS = 1_000_000


def extract(text, first, last, expected):
    """Keep only product equivalence, relative times and ranks among retained requests."""
    need(type(expected["step"]) is int and expected["step"] > 0)
    need(records.live.checksum(text) == expected["digest"])
    items, stats = records.pairs(text, first, last)
    need(stats == expected["stats"])
    need(all(expected[k] == v for k, v in records.compress(items).items()))
    products = sorted((r for r in items if r.route == "product"), key=lambda r: r.index)
    # R318 returns integer durations in completion-line order, not timestamp order.
    times = jitter_delays.extract(text, first, last, expected) if products else []
    duration = dict(zip(sorted(r.stop for r in products), times, strict=True))
    keep = [
        r
        for r in products
        if r.end >= r.start
        and abs(r.end - r.start - duration[r.stop] * NS_PER_MS) <= 2 * NS_PER_MS
    ]
    ranks = {j: rank for rank, j in enumerate(sorted(r.stop for r in keep))}
    starts = {r.index for r in keep}
    paths = {i: row["http.req.path"] for i, _, row in records.logs(text) if i in starts}
    labels = {}
    rows = [
        [
            r.start - first,
            r.end - first,
            ranks[r.stop],
            duration[r.stop],
            r.ambient,
            labels.setdefault(paths[r.index], len(labels)),
        ]
        for r in keep
    ]
    return {
        "step": expected["step"],
        "digest": expected["digest"],
        "stats": stats,
        "n_product": len(products),
        "clock_drop": len(products) - len(rows),
        "rows": rows,
    }


def _read(folder, record, front):
    scene = folder / record["slot"]
    first, last = [
        records.timestamp_ns((scene / name).read_text().strip())
        for name in ("since", "until")
    ]
    need(first is not None and last is not None and first < last)
    if front is None:
        return None
    # Both study audits have already verified the first eligible call and its step.
    # Identical returned pages share a digest. Use the earliest copy only.
    seat = folder / "seats" / record["seats"]["A"]
    for path in sorted((seat / "observed").glob("[0-9][0-9].json")):
        page = h.get(path)
        if page["sha"] == front["digest"]:
            return extract(page["data"], first, last, front)
    raise ValueError("missing frozen frontend page")


def recover(root):
    old = jitter_delays.cues.load_inputs()
    need(records.recover(root) == old)
    new = jitter_score.load_inputs()
    fresh = root / jitter_score.audit.FOLDER
    need(jitter_score.trial.freeze(jitter_score.audit.complete(fresh)) == new)

    earlier = records.earlier.sessions
    prior = records.timing.audit
    groups = (
        ("R313", root / earlier.FRESH, earlier.audit, (records.OLD,)),
        ("R316", root / prior.FOLDER, prior, records.NEW),
        ("R318", fresh, jitter_score.audit, jitter_score.CASES),
    )
    pages = {}
    for study, folder, audit, cases in groups:
        selected = [r for r in audit.receipt(folder) if r["case"] in cases]
        need(sorted(r["case"] for r in selected) == sorted(cases))
        for record in selected:
            k = record["case"]
            cues = new["observations"][k]["cues"] if study == "R318" else old[k]
            pages[f"{study}-{k}"] = _read(folder, record, cues["front"])
    need(len(pages) == 9)
    return pages
