"""R197. Count shared reviews without discarding any of the warnings or quotations."""

import re
from collections import Counter
from pathlib import Path

from scripts import history_specific as general
from scripts import history_transfer as transfer
from triage.boutique import SERVICES

h, require = general.h, general.require
ROOT = Path(__file__).resolve().parents[1] / "docs"
CLOCK = re.compile(r"(?<!\d)(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?!\d)")
SERVICE = re.compile(
    r"(?<![a-z0-9_])(?:"
    + "|".join(map(re.escape, sorted(SERVICES)))
    + r")(?![a-z0-9_])",
    re.IGNORECASE,
)
ARMS = ("separate", "all", "service", "sections", "linked")


def signals(pair):
    require(len(pair) == 2)
    a, b = pair

    def services(r):
        return set(SERVICE.findall(r["phenomenon"].lower()))

    def times(r):
        return set(CLOCK.findall(r["phenomenon"] + " " + r["quote"]))

    return [bool(services(a) & services(b)), bool(times(a) & times(b))]


def decisions(cross, services, times):
    return {
        "separate": False,
        "all": True,
        "service": services,
        "sections": cross,
        "linked": cross and (services or times),
    }


def sources(folder):
    out = {}
    for rid, task, file in (
        (192, general, "HISTORY_SPECIFIC.json"),
        (196, transfer, "HOLMES_TRANSFER.json"),
    ):
        data = h.get(folder / file)
        plan = task.design()
        require(plan.keys() == data.keys())
        for k, (_, a, r) in plan.items():
            if a != "open":
                continue
            require(not data[k]["issue"])
            names = [item[0] for item in data[k]["alerts"]]
            require(len(names) <= 2 and set(names) <= {"body", "list"})
            out[str(rid), k] = (r, names)
    return out


def summarize(rows, folder=ROOT):
    base = sources(folder)
    pairs = {key for key, (_, seq) in base.items() if len(seq) == 2}
    require(
        type(rows) is dict
        and rows.keys() == {f"{n:02}" for n in range(1, len(pairs) + 1)}
    )
    stats = {
        (rid, r): {arm: Counter() for arm in ARMS}
        for rid in ("192", "196")
        for r in (1, 2)
    }
    for (rid, _), (r, seq) in base.items():
        for tally in stats[rid, r].values():
            tally["original"] += len(seq)
            tally["shown"] += len(seq)
    for record in rows.values():
        require(type(record) is list and len(record) == 6)
        rid, k, x, y, service, clock = record
        require((rid, k) in pairs)
        pairs.remove((rid, k))
        require(x in ("M", "D", "U") and y in ("M", "D", "U"))
        require(type(service) is bool and type(clock) is bool)
        code = x if x == y else "U"
        r, seq = base[rid, k]
        for arm, join in decisions(len(set(seq)) == 2, service, clock).items():
            tally = stats[rid, r][arm]
            tally["pairs"] += 1
            if join:
                tally["shown"] -= 1
                tally[{"D": "wrong", "U": "unsure", "M": "correct"}[code]] += 1
            elif code == "M":
                tally["miss"] += 1
    require(not pairs)
    return {rid: [stats[rid, r] for r in (1, 2)] for rid in ("192", "196")}


def read(folder=ROOT):
    return summarize(h.get(folder / "REVIEW_PAIRS.json"), folder)


if __name__ == "__main__":
    print(h.encode(read()))
