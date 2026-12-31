"""R337–338. Build the offline comparison from the published records, never from raw replies."""

from pathlib import Path

from scripts import rpc_result as rpc
from scripts import target_result as target

h, need = rpc.h, rpc.need
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = rpc.DOC.with_name("RPC_REVIEW.html")
TOKEN = "__EVIDENCE_DATA__"


def pack(item):
    if item is None:
        return None
    return [item["service"], item["dispatch"]]


def code():
    result = rpc.verified()
    joined, labels, plan = rpc.stitch(h.get(rpc.DOC)["last"])
    logs = rpc.lock.logs.verified()
    _, pages = rpc.lock.r.data.prepare()
    need(len(joined) == result["score"]["all"]["n"] == 30)
    return {
        k: {
            "truth": labels[k],
            "trace": pages[k]["T"],
            "aliases": [r[1] for r in pages[k]["M"]],
            "logs": logs[k]["services"],
            "target": plan["rules"][k]["operation"],
            "answers": {key: pack(v) for key, v in reply.items()},
        }
        for k, reply in joined.items()
    }


def infra():
    report = target.verified()
    base = target.archive.verified()["rows"]
    labels = target.archive.truth()
    resolved = target.picks.verified()
    pages = target.picks.t.q.inputs()
    need(len(pages) == report["slices"]["all"]["n"] == 90)

    def cell(w):
        return [w["requests"], w["errors"], w.get("p90_ms")] if w else None

    return {
        k: {
            "truth": labels[k],
            "trace": [
                [
                    r["service"],
                    r["operation"],
                    cell(r["before"]),
                    cell(r["after"]),
                    r["change"],
                ]
                for r in q["trace"]
            ],
            "target": resolved[k]["choices"]["operation"],
            "answers": {a: pack(base[k][a]) for a in target.cost.ARMS},
        }
        for k, q in sorted(pages.items())
    }


def render(data):
    template = TEMPLATE.read_text(encoding="utf8")
    need(template.count(TOKEN) == 1 and data)
    return template.replace(TOKEN, h.encode(data).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render({**code(), **infra()}), encoding="utf8", newline="\n")
