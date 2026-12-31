"""R400. Preserve the observed service choices before classifying any reversals."""

from scripts import enum_packets as enum
from scripts import queue_score as queue
from scripts import rpc_result as rpc
from scripts import ticket_transfer_run as train

h, need = queue.h, queue.need
DOC = queue.DOC.with_name("REVERSAL_ARCHIVE.json")
DIGEST = "62ac76307388ffa4cc5e600b412086b946d2cc66a50d7e56a471ad71af8b584c"
SOURCES = (
    queue.s.DIGEST,
    queue.DIGEST,
    enum.DIGEST,
    rpc.lock.FIRST_DIGEST,
    rpc.DIGEST,
    train.DIGEST,
)


def last(source):
    # Some older releases bundle scores with the replay receipts.
    # Read only the frozen last-stage packet after checking the whole file.
    raw = h.get(source.DOC)
    need(h.digest(raw) == source.DIGEST)
    return raw["last"]


def choice(mark):
    if mark is None:
        return None
    name = mark["service"]
    need(name is None or (isinstance(name, str) and name.strip()))
    need(mark["dispatch"] in ("hold", "send"))
    return {"service": name, "dispatch": mark["dispatch"]}


def collect():
    rows = {}

    def add(k, version, arm, first, second):
        key = f"{k}_{version}_{arm}"
        need(key not in rows)
        rows[key] = {
            "case": k,
            "version": version,
            "arm": arm,
            "first": choice(first),
            "last": choice(second),
        }

    plan = queue.s.verified()
    first, _ = queue.s.selection(queue.s.inputs(), plan["first"])
    q = last(queue)
    need(q["jobs"] == plan["order"] and q["seal"] == plan["continuation"])
    expected = [(k, b) for k, v in first.items() if v for b in queue.s.BRANCHES]
    names = next(iter(queue.s.inputs().values()))["services"]
    follow = queue.s.unpack(q, names, expected, False)
    _, repeat = enum.verified()
    need(first.keys() == repeat.keys())
    for k, f in first.items():
        for arm in queue.s.BRANCHES:
            add(k, 329, arm, f, follow.get((k, arm)))
        for arm in enum.e.ORIGINS:
            add(k, 332, arm, f, repeat[k][arm])

    old, initial = rpc.lock.registered()
    later = rpc.lock.read(
        last(rpc), old["jobs"], old["seal"], rpc.lock.verified()["names"]
    )
    for k in rpc.lock.verified()["rules"]:
        for mode in "TM":
            for extra in "PL":
                arm = mode + extra
                add(k, 337, arm, initial.get((k, mode)), later.get((k, arm)))

    rail, _ = train.verified()
    for k, group in rail.items():
        for arm in train.s.BRANCHES:
            add(k, 386, arm, group["first"], group[arm])
    need(len(rows) == 684 and len({r["case"] for r in rows.values()}) == 132)
    return {"sources": list(SOURCES), "rows": dict(sorted(rows.items()))}


def verified():
    raw = h.get(DOC)
    need(h.digest(raw) == DIGEST and raw == collect())
    return raw["rows"]
