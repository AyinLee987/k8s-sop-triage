"""Seal priority queues without the injected service or either continuation."""

from scripts import rank_windows as windows

reg, h, need = windows.reg, windows.h, windows.need
DOC = windows.DOC.with_name("RANK_QUEUE.json")
DIGEST = "a2491dd46c00112298bc9952144fe87bc469ed860fe1c90055f6a446ff5ea18c"


def signals(initial, record):
    service = initial["service"]

    def leading(key):
        x = record[key]
        if x["reason"] is not None or initial["dispatch"] != "send":
            return None
        name = x["metric"]
        return name if name.split("_")[0].replace("-db", "") == service else None

    def same(a, b):
        return bool(leading(a) and leading(a) == leading(b))

    return {
        "priority": False,
        "before": bool(leading("before")),
        "after": bool(leading("after")),
        "repeat": same("before", "after"),
        "original": same("before", "original"),
        "disjoint": same("control", "short"),
        "redis": initial["dispatch"] == "send" and service == "redis",
    }


def rank(first, pages, order, budget):
    need(
        set(first) == set(pages) == set(order)
        and 0 < budget <= len(first) == len(order)
    )
    base = sorted(order, key=lambda k: -first[k]["priority"])
    checks = {k: signals(first[k], pages[k]) for k in base}
    flags = {m: [k for k in base if checks[k][m]] for m in checks[base[0]]}
    queues = {
        m: (raised + [k for k in base if k not in raised])[:budget]
        for m, raised in flags.items()
    }
    return {"priority": base, "flags": flags, "queues": queues}


def collect():
    saved = reg.verified()
    first, old = reg.selection(reg.inputs(), saved["first"])
    need(all(first.values()) and old["budget"] == 30)
    obj = rank(first, windows.verified(), old["tie_order"], old["budget"])
    need(obj["queues"]["priority"] == old["priority"])
    return {"initial": reg.DIGEST, "source": windows.DIGEST, **obj}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == collect())
    return obj
