"""R328. Reconcile eight registered decisions, their forks and independent support reviews."""

from collections import Counter

from scripts import priority_review_score as history
from scripts import rpc_split_choice as choice
from scripts import rpc_split_sessions as s

h, need = s.h, s.need
DOC = s.DOC.with_name("RPC_SPLIT.json")
DIGEST = "2fe48d00bc8fecf865563af9be89a5e5025f75836df0a6a7a296a40f57029c57"


def unpack(part, expected, phase):
    """Require the complete scheduled roster, even for missing or bad answers."""
    need(part["jobs"] == s.shuffled(expected, phase))
    schema = (s.FIRST, s.FINAL, s.CHECK)[phase]
    seal = part["seal"]
    need(seal["model"] == (h.EDITOR if phase == 2 else h.EXECUTOR))
    need(seal["effort"] == "high" and seal["shape"] == h.digest(schema))
    need(part["records"].keys() == part["jobs"].keys())
    result = {}
    for key, job in part["jobs"].items():
        row = part["records"][key]
        need((row["marks"] is None) == bool(row["issue"]))
        usage = row["usage"]
        if usage is not None:
            need(
                len(usage) == 3
                and all(type(x) is int and x >= 0 for x in usage)
                and usage[0] >= usage[2]
            )
        raw = row["marks"]
        if raw is None:
            continue
        fmt = schema["properties"]
        required = {k for k, v in fmt.items() if "enum" in v}
        need(
            raw.keys() == required | {"sha"}
            and s.re.fullmatch(r"[a-f0-9]{64}", raw["sha"])
        )
        need(all(raw[k] in fmt[k]["enum"] for k in required))
        result[tuple(job)] = {k: v for k, v in raw.items() if k != "sha"}
    return result


def build(pages, data):
    need(data["source"] == s.DIGEST)
    roster = s.register(pages)
    need(data["first"]["seal"] == roster.seal())
    keys = {tuple(k): None for k in roster.jobs.values()}
    registered = unpack(data["first"], keys, 0)
    pending = {}
    need(len(data["reads"]) == len(registered))
    for pair, r in zip(sorted(registered), data["reads"], strict=True):
        k, i = pair
        need((r["case"], r["copy"]) == pair)
        need(s.re.fullmatch(r"[a-f0-9]{64}", r["prefix"]))
        need(r["requested"] == registered[pair]["tool"])
        need(r["branches"].keys() == set(s.TOOLS))
        need(r["returned"] == r["branches"][r["requested"]])
        for arm in s.TOOLS:
            view = s.read_tool(pages[k], arm)
            need(r["branches"][arm] == (h.digest(view) if view is not None else None))
            if view is not None:
                pending[k, i, arm] = None
    continued = unpack(data["last"], pending, 1)
    reports = {(k, i, "first"): rec for (k, i), rec in registered.items()} | continued
    reviews = unpack(data["support"], reports, 2)

    def by_slot(records):
        return {
            k: {i: {t: records.get((k, i, t)) for t in s.ORDER} for i in s.COPIES}
            for k in pages
        }

    rows = by_slot(reports)
    counts = {}
    for arm in (*s.ORDER, "free"):
        grades = []
        for k, i in keys:
            r = rows[k][i]
            name = arm if arm != "free" else (r["first"] or {}).get("tool")
            grades.append(reviews.get((k, i, name)))
        counts[arm] = {
            axis: dict(
                sorted(Counter(g[axis] if g else "missing" for g in grades).items())
            )
            for axis in ("support", "conflict")
        }
    return {
        "rows": rows,
        "reviews": by_slot(reviews),
        "results": choice.score(rows, pages, s.audit.fixture.CASES),
        "support": counts,
        "usage": {
            p: history.costs(data[p]["records"]) for p in ("first", "last", "support")
        },
    }


def recover(root):
    data = s.recover(root)
    return {"data": data, "score": build(s.verified(), data)}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    need(obj["score"] == build(s.verified(), obj["data"]))
    return obj["score"]


if __name__ == "__main__":
    score = verified()
    print(h.encode(score["results"]["decision"]))
    print(h.encode(score["results"]["arms"]))
    print(h.encode(score["support"]))
    print(h.encode(score["usage"]))
