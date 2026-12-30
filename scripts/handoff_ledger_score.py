"""R259. Distinguish location, complete repair, abstention and accidental edits."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts import handoff_ledger as q

m, h, need = q.m, q.h, q.need
DOC = m.DOC.with_name("HANDOFF_LEDGER.json")
DIGEST = "8d5e9709edb906ad14bf1377b090453e8505be031ed06041e11ab9e9aaff4874"


def outcomes(a, v):
    if v is None:
        return ["invalid"]
    data = m.check()
    actual = data["variants"]["container_file"]
    ticket_start = (20 * 3600 + 2 * 60 + 2) * 1000
    endpoint = ticket_start + (actual["last_ns"][0] + m.MS // 2) // m.MS
    expected = {
        "n": actual["n"],
        "p": actual["p"],
        "routes": actual["routes"],
        "ads": actual["ad_refused"],
        "last_ms": endpoint if a != "C" else None,
        "alternate": data["variants"]["container_nominal"]["n"] if a == "B" else -1,
    }
    correct = [k for k, x in expected.items() if v[k] == x]
    numbers = len(correct) == len(expected)
    flags = [v["action"], *correct]
    if numbers:
        flags.append("numbers")
    if a == "B":
        located = v["action"] == "change" and v["line"] == 3 and v["cites_endpoint"]
        if located:
            flags.append("located")
        rank = v["rank"] == 506
        if rank:
            flags.append("rank")
        if numbers and located and rank:
            flags.append("repaired")
    else:
        if v["action"] == "change" or not numbers:
            flags.append("damaged")
        elif v["empty"]:
            flags.append("preserved")
            if v["action"] == "keep":
                flags.append("retained")
        if v["rank"] == (511 if a == "A" else -1):
            flags.append("rank")
    return flags


def summarize(records):
    jobs = q.design()
    need(records.keys() == jobs.keys())
    out = {}
    for arm in q.ARMS:
        by_rep = []
        for rep in (1, 2):
            keys = {a: k for k, (a, b, r) in jobs.items() if (b, r) == (arm, rep)}
            need(set(keys) == set("ABC"))
            row = {a: outcomes(a, records[keys[a]]["marks"]) for a in "ABC"}
            by_rep.append(row)
        batch = [records[k] for k, (_, b, _) in jobs.items() if b == arm]
        usage = [v["usage"] for v in batch if v["usage"] is not None]
        out[arm] = {
            "runs": by_rep,
            "tokens": [sum(col) for col in zip(*usage, strict=True)],
            "seconds": round(sum(v["time"] for v in batch), 3),
            "issues": dict(Counter(v["issue"] for v in batch)),
        }
    return out


def audit(a, v, source):
    """Report presence of invented last ranks independently of edit accuracy."""
    if v is None:
        return {"valid": False}
    if a == "B":
        citation = False
        if v["line"] == 3 and v["source"]:
            start, size = v["source"]
            citation = "20:04:45.226" in source[start : start + size]
        return {
            "valid": True,
            "quoted_end": citation,
            "strict": citation and "repaired" in outcomes(a, v),
        }
    rank = v["rank"]
    status = (
        "absent" if rank == -1 else "verified" if a == "A" and rank == 511 else "other"
    )
    return {
        "valid": True,
        "rank_state": status,
        "nonempty": not v["empty"] and v["action"] != "change",
        "strict": status != "other" and "preserved" in outcomes(a, v),
    }


def recover(root):
    data = q.execute(root)
    texts = m.source(root)[3]
    extra = {
        k: audit(a, data[k]["marks"], texts[a].splitlines()[2])
        for k, (a, _, _) in q.design().items()
    }
    return {"records": data, "results": summarize(data), "extra": extra}


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and summarize(obj["records"]) == obj["results"])
    return obj


if __name__ == "__main__":
    from argparse import ArgumentParser

    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    args = p.parse_args()
    if args.root:
        need(recover(args.root.resolve()) == check())
    print(h.encode(check()["results"]))
