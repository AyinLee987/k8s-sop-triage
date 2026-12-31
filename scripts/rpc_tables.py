"""R337. Project the exact same trace summary with and without operation names."""

from fractions import Fraction
from random import Random

from scripts import path_summary, status_archive
from scripts import queue_sessions as q

h, need = q.h, q.need
SEED = 202612337


def keys():
    pools = {tuple(entry["services"]) for entry in q.inputs().values()}
    need(len(pools) == 1)
    services = list(pools.pop())
    need(len(services) == 16 and services == sorted(set(services)))
    return services


def packet(rows, case):
    """A bijection per ticket preserves repeats, the emitting service, and order."""
    names = sorted({row[1] for row in rows})
    Random(f"{SEED}/{case}").shuffle(names)
    aliases = {s: f"op-{i:02d}" for i, s in enumerate(names, 1)}
    original = [list(row) for row in rows]
    hidden = [[row[0], aliases[row[1]], *row[2:]] for row in rows]
    return {"T": original, "M": hidden}


def mapping(operation, services):
    key = path_summary.operation(operation)
    if not key:
        return None
    name = key.split("/")[0].split(".")[-1].lower()
    return name if name in services else None


def peak(values):
    """Every equal leader must map to the same identifiable outcome."""
    high = max((v for v, _ in values), default=0)
    if high <= 0:
        return None
    best = {item for v, item in values if v == high}
    return best.pop() if len(best) == 1 else None


def simple(trace, services, logs):
    deltas = []
    for _, method, before, after, _ in trace:
        if before and after and before[1] is not None and after[1] is not None:
            deltas.append((after[1] - before[1], mapping(method, services)))
    count = []
    rate = []
    for service, (early, late) in sorted(logs.items()):
        need(service in services and all(0 <= x[1] <= x[0] for x in (early, late)))
        if early[0] and late[0]:
            count.append((late[1] - early[1], service))
            rate.append(
                (Fraction(late[1], late[0]) - Fraction(early[1], early[0]), service)
            )
    return {
        "emitter": trace[0][0],
        "operation": mapping(trace[0][1], services),
        "increase": peak(deltas),
        "lines": peak(count),
        "rate": peak(rate),
        "covered": bool(count),
    }


def prepare():
    services = keys()
    pages = status_archive.verified()
    return services, {k: packet(row["tools"]["A"], k) for k, row in pages.items()}
