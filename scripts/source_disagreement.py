"""R401. Freeze the two rankings and abstain on ambiguous displayed leaders."""

from itertools import pairwise

from scripts import rank_units as rank
from scripts import rank_units_result as original
from scripts import trace_duo as rpc

h, need = rank.h, rank.need
DOC = rank.DOC.with_name("SOURCE_DISAGREEMENT.json")
DIGEST = "02b6c535e5d05c9fe8f2e558d40023cc83cf3c6f6f195b85e55a21d23ead9f12"
SOURCES = [rank.DIGEST, rpc.DIGEST, rpc.s.INPUT]


def summarize(rows):
    """Rows are (resolved service or None, displayed score). Retain tied rank one."""
    need(0 < len(rows) <= 20 and all(x[1] >= y[1] for x, y in pairwise(rows)))
    name, best = rows[0]
    leaders = [s for s, x in rows if x == best]
    reason = None
    if len(leaders) == 20:
        reason = "truncated"
    elif None in leaders:
        reason = "unmapped"
    elif len(set(leaders)) > 1:
        reason = "tie"
    pick = name if not reason else None

    def gap(i):
        if i is None or pick is None or best <= 0 or rows[i][1] <= 0:
            return None
        return (best - rows[i][1]) / best

    other = next((i for i, (s, _) in enumerate(rows) if s and s != name), None)
    return {
        "pick": pick,
        "leader": name,
        "reason": reason,
        "ties": len(leaders),
        "best": best,
        "second": gap(1 if len(rows) > 1 else None),
        "other": gap(other),
    }


def one(page, record, paired):
    names = page["services"]
    saved = {v["name"]: v["score"] for v in page["metrics"]}
    out = {}
    for m in ("raw", "std", "drop"):
        board = rank.board(record, "base", m)

        def service(v):
            name = original.read([v])["service"]
            return name if name in names else None

        first = board[0]["name"]
        out[m] = {
            **summarize([(service(v), v["score"]) for v in board]),
            "metric": first,
            "original": saved.get(first),
        }
    trace = page["trace"]
    result = summarize(
        [(rpc.tables.mapping(v["operation"], names), v["change"]) for v in trace]
    )
    need(result["leader"] == paired["targets"]["top"])

    def requests(i):
        return [(trace[i][f] or {}).get("requests") for f in ("before", "after")]

    out["top"] = {**result, "source": trace[0]["service"], "requests": requests(0)}
    out["duo"] = {
        "pick": paired["targets"]["duo"],
        "second": None,
        "other": None,
        "lines": [p["id"] for p in paired["selected"]],
        "requests": [requests(p["id"] - 1) for p in paired["selected"]],
    }
    return out


def collect():
    pages = rpc.s.inputs()
    records = rank.verified()
    paired = rpc.verified()
    need(len(pages) == 90 and pages.keys() == records.keys() == paired.keys())
    items = {k: one(page, records[k], paired[k]) for k, page in pages.items()}
    return {"sources": SOURCES, "items": items}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d["items"]
