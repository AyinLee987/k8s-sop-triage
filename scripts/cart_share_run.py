"""R429. Verify the sealed 6.2 Sol handoffs against their own intake only."""

from collections import Counter

from scripts import cart_share as t

h, need = t.h, t.need
DOC = t.DOC.with_name("CART_SHARE_RUN.json")
DIGEST = "24997b576595a17ee206b853554e7f2809666f121ee9f18ef780ed89af0a4dc8"


def decode(packet):
    plan = t.verified()
    need(packet.keys() == {"plan", "first", "follow"} and packet["plan"] == t.DIGEST)
    cases = plan["tickets"]
    table = {k: dict.fromkeys(v["variants"]) for k, v in cases.items()}
    records = []
    earlier = {}
    for part, which in (("first", "front"), ("follow", "back")):
        r = packet[part]
        if part == "follow" and not earlier:
            need(r is None)
            break
        task = t.stage(cases, plan[which], None if part == "first" else earlier)
        need(r.keys() == {"jobs", "records", "seal"} and task.seal() == r["seal"])
        need(task.jobs == r["jobs"] and r["records"].keys() == task.jobs.keys())
        for j, (k, a) in task.jobs.items():
            record = r["records"][j]
            need(record.keys() == {"issue", "usage", "time", "marks"})
            records.append(record)
            mark = record["marks"]
            if record["issue"]:
                need(mark is None)
                continue
            need(mark.keys() == {"share", "record", "sha"} and len(mark["sha"]) == 64)
            t.mark(
                {
                    "share": mark["share"],
                    "record": mark["record"],
                    "evidence": "checked",
                }
            )
            table[k][a] = mark
            if part == "first":
                earlier[k] = mark
    tokens = [r["usage"] for r in records if r["usage"] is not None]
    cost = {
        "calls": len(records),
        "usage_known": len(tokens),
        "issues": dict(Counter(r["issue"] for r in records if r["issue"])),
        "tokens": [sum(x[i] for x in tokens) for i in range(3)],
        "seconds": round(sum(r["time"] for r in records), 3),
    }
    return table, cost


def collect(root):
    data = t.play(root)
    decode(data)
    return data


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    decode(packet)
    return packet
