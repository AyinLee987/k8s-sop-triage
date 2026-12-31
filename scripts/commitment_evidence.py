"""R387. Lock features from accepted decisions without the answer keys."""

import re
from collections import Counter

from scripts import dispatch_archive as old
from scripts import rpc_lock as rpc
from scripts import ticket_transfer_run as rail

h, need = rail.h, rail.need
DOC = rail.DOC.with_name("COMMITMENT_EVIDENCE.json")
DIGEST = "fdc9472d15f1c1d7a6e3ddf11a4a5e545348d49e398f0bbbc82f4f21fccb1112"
BASES = [old.s.DIGEST, old.prior.DIGEST, rpc.FIRST_DIGEST, rail.DIGEST]
SENTENCE = re.compile(r"[^;；。?？!！\n\r]+")
GAP = re.compile(
    r"(?:无法|不能|难以|未能|尚未|不足以|尚不能|不可|未可)"
    r"[^,，;；。?？!！\n\r]{0,8}?"
    r"(?:区分|分辨|判断|判定|确定|确认|断定|排除|辨别)"
)
CATEGORIES = {
    "client": "调用方|调用侧|客户端|上游",
    "server": "服务端|被调|下游",
    "link": "网络|链路|传输",
    "store": "数据库|存储|Mongo|Redis",
    "local": "自身|本地|本服务",
}


def flags(text, names):
    need(isinstance(text, str) and text.strip())
    nameset = set(names)
    phrases = []
    for segment in SENTENCE.finditer(text):
        s = segment.group()
        g = GAP.search(s)
        if not g:
            continue
        tokens = set(re.findall(r"[a-zA-Z0-9_-]+", s))
        roles = [
            k
            for k, pattern in CATEGORIES.items()
            if re.search(pattern, s, re.IGNORECASE)
        ]
        phrases.append(
            {
                "range": list(segment.span()),
                "gap": [segment.start() + p for p in g.span()],
                "names": sorted(nameset.intersection(tokens)),
                "roles": roles,
            }
        )
    return {
        "word": bool(old.WORDS.search(text)),
        "D": bool(phrases),
        "L": any(max(len(p["names"]), len(p["roles"])) >= 2 for p in phrases),
        "phrases": phrases,
    }


def record(case, arm, first, final, text, names):
    need(first["dispatch"] in ("send", "hold") and final["dispatch"] == "send")
    need(first["service"] in names and final["service"] in names)
    need(all(re.fullmatch("[0-9a-f]{64}", m["sha"]) for m in (first, final)))
    return {
        "case": case,
        "arm": arm,
        "first": first["service"],
        "prior": first["dispatch"],
        "service": final["service"],
        "hashes": [first["sha"], final["sha"]],
        "size": len(text),
        **flags(text, names),
    }


def projected(part):
    return {tuple(v): part["records"][j]["marks"] for j, v in part["jobs"].items()}


def sessions(root):
    rows, cards = old.extract(root)
    records = old.source()
    names = old.e.verified()["services"]
    for k, group in rows.items():
        for arm in old.e.ORIGINS:
            if group[arm]["dispatch"] == "send":
                yield (
                    k,
                    arm,
                    records[k]["first"],
                    records[k][arm],
                    cards[k, arm]["evidence"],
                    names,
                )

    from scripts import rpc_result

    frozen, task = rpc.freeze(root)
    need(frozen == rpc.registered()[0])
    latest, raw = rpc.r.read(task, root / rpc.r.FOLDER / "review", False)
    packet = h.get(rpc_result.DOC)
    need(h.digest(packet) == rpc_result.DIGEST and latest == packet["last"])
    names = rpc.verified()["names"]
    initial = projected(frozen["first"]["part"])
    for (k, arm), v in projected(latest["part"]).items():
        if arm in ("TL", "ML") and v["dispatch"] == "send":
            ans = raw[k, arm]
            need(h.digest(ans) == v["sha"])
            yield k, arm, initial[k, arm[0]], v, ans["evidence"], names

    path = root / rail.FOLDER
    start, raw = rail.play(rail.stage(), path / "first", False)
    last, answers = rail.play(rail.stage(raw), path / "review", False)
    packet = {"input": rail.t.DIGEST, "first": start, "review": last}
    need(h.digest(packet) == rail.DIGEST and packet == h.get(rail.DOC))
    initial = projected(start)
    pages = rail.pages()
    for (k, arm), v in projected(last).items():
        if arm == "extra" and v["dispatch"] == "send":
            ans = answers[k, arm]
            need(h.digest(ans) == v["sha"])
            yield k, "TT", initial[k,], v, ans["evidence"], pages[k]["services"]


def validate(rows):
    count = Counter(r["arm"] for r in rows.values())
    need(
        count == {"A1": 85, "B1": 89, "A2": 84, "B2": 89, "TL": 25, "ML": 16, "TT": 12}
    )
    for key, p in rows.items():
        need(key == p["case"] + "_" + p["arm"])
        need(p["D"] == bool(p["phrases"]))
        need(
            p["L"]
            == any(max(len(v["roles"]), len(v["names"])) >= 2 for v in p["phrases"])
        )
        for v in p["phrases"]:
            a, b = v["range"]
            i, j = v["gap"]
            need(0 <= a <= i < j <= b <= p["size"])
            need(set(v["roles"]).issubset(CATEGORIES))


def collect(root):
    rows = {}
    for k, arm, *parts in sessions(root):
        key = k + "_" + arm
        need(key not in rows)
        rows[key] = record(k, arm, *parts)
    validate(rows)
    return {"sources": BASES, "rows": dict(sorted(rows.items()))}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["sources"] == BASES)
    validate(data["rows"])
    return data["rows"]
