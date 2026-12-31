"""R337–342. Show the diagnoses, independent reviews and suspected sources."""

from pathlib import Path

from scripts import focus_result as focus
from scripts import rpc_result as rpc
from scripts import target_result as target
from scripts import veto_logs
from scripts import witness_result as witness

h, need = rpc.h, rpc.need
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = rpc.DOC.with_name("RPC_REVIEW.html")
TOKEN = "__EVIDENCE_DATA__"


def pack(item):
    if item is None:
        return None
    return [item["service"], item["dispatch"]]


def public_checks():
    witness.verified()
    answers = witness.read(h.get(witness.DOC)["block"], witness.s.verified())
    return {
        k: {a: [x["wrong"], x["approve"]] if x else None for a, x in group.items()}
        for k, group in answers.items()
    }


def focus_fields(arm, reply):
    if reply is None:
        return None
    return {
        "inspect": reply["pick"] if arm == "I" else reply.get("inspect"),
        "source": None if arm == "I" else reply["pick"],
        "wrong": reply["wrong"],
        "approve": reply["approve"],
    }


def focus_checks():
    focus.verified()
    answers, order = focus.read(
        h.get(focus.DOC)["block"],
        focus.s.verified(),
        focus.s.previous.lock.verified()["names"],
    )
    return {
        k: {"order": order[k], **{a: focus_fields(a, x) for a, x in group.items()}}
        for k, group in answers.items()
    }


def code():
    result = rpc.verified()
    joined, labels, plan = rpc.stitch(h.get(rpc.DOC)["last"])
    logs = rpc.lock.logs.verified()
    _, pages = rpc.lock.r.data.prepare()
    checks = public_checks()
    questions = focus_checks()
    need(len(joined) == result["score"]["all"]["n"] == 30)
    return {
        k: {
            "truth": labels[k],
            "trace": pages[k]["T"],
            "aliases": [r[1] for r in pages[k]["M"]],
            "logs": logs[k]["services"],
            "target": plan["rules"][k]["operation"],
            "checks": {mode: checks[k + mode] for mode in ("T", "M")},
            "focus": {mode: questions[k + mode] for mode in ("T", "M")},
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
    logs = veto_logs.verified()
    need(len(pages) == report["slices"]["all"]["n"] == 90)

    def cell(w):
        return [w["requests"], w["errors"], w.get("p90_ms")] if w else None

    return {
        k: {
            "truth": labels[k],
            "initial": pack(base[k]["first"]),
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
            "outside": logs[k]["services"].get(q["trace"][0]["service"]),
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
