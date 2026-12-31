"""R334. Screen only visible RPC operation summaries. No outcomes or service rules."""

import re
from collections import Counter, defaultdict
from itertools import permutations

from scripts import queue_sessions as source

h, need = source.h, source.need
DOC = source.DOC / "PATH_SUMMARY.json"
DIGEST = "fda2af903504ad32f8e0beb7fc144975c2751e6823663f239953ee690e39d267"
# Exactly one method segment. Do not match by suffix or strip multiple prefixes.
RPC = re.compile(r"[A-Za-z0-9_-]+(?:[.][A-Za-z0-9_-]+)*/[A-Za-z0-9_-]+")
MIN = 30
JUMP = 50000
QUIET = 10000


def operation(raw, literal=False):
    if not isinstance(raw, str):
        return None
    if raw.startswith("/"):
        key = raw[1:]
    elif raw.startswith("grpc.hipstershop."):
        key = raw[5:]
    else:
        key = raw
    if RPC.fullmatch(key):
        return raw if literal else key
    return None


def change(x):
    return x[1] - x[0]


def quiet(x):
    return abs(change(x)) <= QUIET


def asymmetric(left, right):
    # All inputs in microseconds, including the two sides of published P50s.
    return change(left) >= JUMP and left[1] >= 2 * left[0] and quiet(right)


def screen(trace, literal=False):
    groups = defaultdict(list)
    for row in trace:
        op = operation(row["operation"], literal)
        if op is not None:
            groups[op, row["service"]].append(row)
    usable = defaultdict(dict)
    stats = Counter()
    for (op, service), records in sorted(groups.items()):
        if len(records) > 1:
            stats["ambiguous"] += 1
            continue
        values = [records[0][t] for t in ("before", "after")]
        if any(v is None or v["requests"] < MIN for v in values):
            stats["sparse"] += 1
            continue
        usable[op][service] = [round(v["p50_ms"] * 1000) for v in values]
    slow = []
    for op, services in usable.items():
        stats["comparisons"] += len(services) * (len(services) - 1) // 2
        for a, b in permutations(services, 2):
            if asymmetric(services[a], services[b]):
                slow.append([a, b, op])
    return {
        "unparsed": len(trace) - sum(map(len, groups.values())),
        **{k: stats[k] for k in ("ambiguous", "sparse", "comparisons")},
        "slow": slow,
    }


def build():
    return {
        "source": source.INPUT,
        "observations": {
            k: {
                mode: screen(page["trace"], mode == "literal")
                for mode in ("normalized", "literal")
            }
            for k, page in sorted(source.inputs().items())
        },
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and h.encode(obj) == h.encode(build()))
    return obj["observations"]
