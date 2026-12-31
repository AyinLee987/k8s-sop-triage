"""R333. Extract only the original selected service and its explanation for masked review."""

import re

from scripts import enum_packets as prior
from scripts import queue_score as old

s, e, h, need = prior.s, prior.e, prior.h, prior.need
ORIGINS = ("first", *e.ORIGINS)
WORDS = re.compile("缺|未见|未给|未提供|无法|不能|尚无|不足|不明|难以|待查|待核")
DOC = s.DOC / "DISPATCH_BASE.json"
DIGEST = "3903956be99910f4f4e1a5a2f453d01ff36a4642701cf7001bfeacc1cd9c3f74"


def source():
    initial = s.verified()["first"]
    first = {k[0]: initial["records"][j]["marks"] for j, k in initial["jobs"].items()}
    _, later = prior.verified()
    need(first.keys() == later.keys())
    return {k: {"first": first[k], **later[k]} for k in sorted(first)}


def project(records, answer):
    need(set(answer) == {(k, r) for k in records for r in ORIGINS})
    rows, cards = {}, {}
    for k, group in records.items():
        rows[k] = {}
        for r in ORIGINS:
            saved = group[r]
            item = answer[k, r]
            need(saved and item and saved["sha"] == h.digest(item))
            need(all(saved[key] == item[key] for key in ("service", "dispatch")))
            body = item["evidence"]
            need(isinstance(body, str) and body.strip())
            rows[k][r] = {
                "service": item["service"],
                "dispatch": item["dispatch"],
                "word": bool(WORDS.search(body)),
            }
            cards[k, r] = {"service": item["service"], "evidence": body}
    return rows, cards


def extract(root):
    raw = s.play(s.stage(s.inputs()), root / s.FOLDER / "first", False)
    need(raw[0] == s.verified()["first"])
    later, _, answers = prior.plan(root)
    need(later == prior.verified()[0])
    answers.update({(k, "first"): v for (k,), v in raw[1].items()})
    return project(source(), answers)


def truth():
    old.verified()
    obj = h.get(old.DOC)
    need(h.digest(obj) == old.DIGEST)
    return obj["truth"]


def baseline(rows):
    from scripts import dispatch_policy

    return {
        "initial": s.DIGEST,
        "later": prior.DIGEST,
        "rows": rows,
        "score": dispatch_policy.score(rows, truth()),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    records = source()
    rows = obj["rows"]
    need(rows.keys() == records.keys())
    for k, group in rows.items():
        need(tuple(group) == ORIGINS)
        for r, item in group.items():
            need(item.keys() == {"service", "dispatch", "word"})
            need(type(item["word"]) is bool)
            need(
                all(records[k][r][key] == item[key] for key in ("service", "dispatch"))
            )
    need(h.encode(baseline(rows)) == h.encode(obj))
    return obj
