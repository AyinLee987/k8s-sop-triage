"""R452. Preserve the three completed turns when the credit balance reached zero."""

import json

from scripts import ping_menu as menu
from scripts import ping_sequence as seq

t, h, need = menu.t, menu.h, menu.need
DOC = menu.DOC.with_name("PING_MENU_PARTIAL.json")
DIGEST = "8a2fb04483ee9380c59df439f2daf28c2f31b3fd43634fdc609cb43c8a9c80d1"
COMPLETED = 3


def summarize(rows, lock):
    need(len(rows) == COMPLETED < len(lock["jobs"]))
    plan = t.prior.verified()
    truth = seq.score.actual()
    table = []
    for i, row in enumerate(rows):
        cell = lock["jobs"][i]["cell"]
        need(row["cell"] == cell and row["clean"] and row["calls"] == 1)
        k, direct, pos, r = cell
        paper = plan["items"][k]
        reading = menu.view(plan, cell)["menus"][k][r]
        need(list(reading)[pos - 1] == direct)
        kind = reading[row["page"]]
        need((row["page"] == direct) == (kind == "direct"))
        core = paper["core"]
        rule = t.prior.source.predict(
            core["调用方毫秒"],
            core["HMGET往返毫秒"],
            paper["via"],
            0 if paper["direct"] == "<1" else paper["direct"],
        )["pair"]
        grade = seq.score.grade(row["final"], truth[k])
        table.append(
            {
                "case": k,
                "target": truth[k],
                "selected": kind,
                "position": list(reading).index(row["page"]) + 1,
                "shown_ms": paper[kind],
                "priority": row["final"]["check"],
                "correct": grade["first_ok"],
                "errors": grade["mistakes"],
                "fixed": seq.score.TYPES[rule],
            }
        )
    return {
        "planned": len(lock["jobs"]),
        "complete": len(rows),
        "not_run": len(lock["jobs"]) - len(rows),
        "table": table,
        "seconds": round(sum(row["elapsed"] for row in rows), 3),
        "tokens": [sum(row["tokens"][i] for row in rows) for i in range(3)],
    }


def collect(root):
    lock = menu.verified()
    plan = t.prior.verified()
    folder = root / menu.FOLDER / t.FOLDER
    need(
        sorted(p.name for p in folder.iterdir())
        == [f"{i:02}" for i in range(1, COMPLETED + 1)]
    )
    rows = []
    for i, entry in enumerate(lock["jobs"][:COMPLETED], 1):
        seat = folder / f"{i:02}"
        record = h.get(seat / "public.json")
        cfg = h.get(seat / "sample.json")
        material = t.make(menu.view(plan, entry["cell"]), entry["job"])
        need(
            record["input"] == entry["input"] == h.digest(material)
            and cfg == material[1]
        )
        wire = [
            json.loads(x)
            for x in (seat / "wire.jsonl").read_text(encoding="utf8").splitlines()
        ]
        rows.append({"cell": entry["cell"], **seq.audit(record, wire, cfg, "A")})
    return {"source": menu.DIGEST, "rows": rows, "summary": summarize(rows, lock)}


def verified():
    d = h.get(DOC)
    need(d["source"] == menu.DIGEST and h.digest(d) == DIGEST)
    need(d["summary"] == summarize(d["rows"], menu.verified()))
    return d
