"""Compare the first suggested check with the Holmes alert surface, offline."""

import csv
import json
import random

from scripts import shift_reading as s

COVERAGE = {"all", "part", "none", "vague", "absent"}
GAPS = {"ok", "grain", "field", "outside", "mixed", "vague", "absent"}
FIELDS = ("cover", "gap", "split", "alt")
COLUMNS = (
    "run",
    "arm",
    "event",
    "prior",
    *(f"{r}_{k}" for r in "ab" for k in FIELDS),
    "same",
    "full",
    "distinct",
    "both",
    "either",
)


def selected(base, papers):
    data = s.materials(base, papers, 1)
    result = {k: x for k, x in data.items() if k[1] != "copy"}
    keys = {(run, arm) for run in s.FOCUS for arm in ("default", "append", "version")}
    if set(result) != keys or any(
        not x or not x["note"] or not x["event"] for x in result.values()
    ):
        raise ValueError("incomplete handoffs")
    return result


def order(data, reader):
    keys = sorted(data)
    random.Random(2026122995 + "AB".index(reader)).shuffle(keys)
    return {f"{i:02}": k for i, k in enumerate(keys, 1)}


def packet(data, reader):
    return [
        {"id": i, "focus": s.FOCUS[k[0]], "text": data[k]["note"]}
        for i, k in order(data, reader).items()
    ]


def pack(base, data):
    for reader in "AB":
        folder = base / reader
        folder.mkdir(parents=True)
        s.n.h.put(folder / "notes.json", packet(data, reader))


def validate(v, note):
    cover, gap = v["cover"], v["gap"]
    match = {"all": "ok", "vague": "vague", "absent": "absent"}
    if (
        cover not in COVERAGE
        or gap not in GAPS
        or (gap != match[cover] if cover in match else gap in match.values())
        or type(v["split"]) is not bool
        or type(v["alt"]) is not bool
        or not isinstance(v["quote"], str)
        or v["quote"] not in note
        or (not v["quote"].strip() and cover != "absent")
        or not isinstance(v["reason"], str)
        or not v["reason"].strip()
        or (cover in {"vague", "absent"} and v["split"])
        or (cover == "absent" and v["alt"])
    ):
        raise ValueError("invalid reading")


def read(base, data, reader):
    folder = base / reader
    if s.n.h.get(folder / "notes.json") != packet(data, reader):
        raise ValueError("modified packet")
    result = {}
    mapping = order(data, reader)
    for line in (folder / "votes.jsonl").read_text("utf-8-sig").splitlines():
        v = json.loads(line)
        if v["id"] not in mapping or mapping[v["id"]] in result:
            raise ValueError("unknown or repeated vote")
        k = mapping[v["id"]]
        validate(v, data[k]["note"])
        result[k] = v
    if result.keys() != data.keys():
        raise ValueError("missing votes")
    return result


def earlier(path, data):
    out = {}
    with path.open(encoding="utf-8-sig", newline="") as fp:
        for v in csv.DictReader(fp):
            if v["arm"] == "copy" or v["trial"] != "1":
                continue
            k = v["run"], v["arm"]
            if (
                k not in data
                or k in out
                or not v["event"]
                or v["event"] != data[k]["event"]
            ):
                raise ValueError("handoff linkage")
            pair = v["a_check"], v["b_check"]
            if not set(pair) <= {"1", "0"}:
                raise ValueError("bad check")
            out[k] = int(pair == ("1", "1"))
    if out.keys() != data.keys():
        raise ValueError("incomplete comparison")
    return out


def join(k, event, prior, a, b, same):
    if type(same) is not bool:
        raise ValueError("compare action identity")
    full = same and a["cover"] == b["cover"] == "all"
    distinct = same and a["split"] and b["split"]
    both = full and distinct
    either = both or (a["alt"] and b["alt"])
    return (
        *k,
        event,
        prior,
        *(
            int(v[f]) if isinstance(v[f], bool) else v[f]
            for v in (a, b)
            for f in FIELDS
        ),
        *(int(x) for x in (same, full, distinct, both, either)),
    )


def rows(base, data, path, alignment):
    prior = earlier(path, data)
    a, b = (read(base, data, r) for r in "AB")
    if alignment.keys() != data.keys():
        raise ValueError("incomplete action review")
    yield COLUMNS
    for k in sorted(data):
        yield join(k, data[k]["event"], prior[k], a[k], b[k], alignment[k])
