"""Grade blind, de-duplicated reports with independent readers. Store all prose privately."""

import csv
import random
import sys
from collections import defaultdict
from pathlib import Path

from scripts import harness_session as h
from scripts import window_count_amend as c

# Ordered groups of equivalent occurrences. All indices are one-based.
GROUPS = {
    "FL04-r1": ((9, 45, 88),),
    "FL04-r2": ((54,), (114,)),
    "FL09-r1": ((8,),),
    "FL10-r3": ((37, 131),),
}
NOTES = {
    "FL04-r1": "#9 排除 _healthz，4 分钟没有返回日志。保留缺少逐请求日志和不能直接取服务端耗时，不推断没有请求。",
    "FL04-r2": "#13 无文本筛选，#19 一小时有5行。#35 用 slow|warn|error|latency 筛 Redis，2行又全被时间排除。保留其余健康读数和RTT未测，日志依据须限于本次筛查。",
    "FL09-r1": "#7 排除 _healthz。#20 匹配 error|Error|ERROR|fail|warn|500|timeout 并排除 health。有请求到达有独立依据，保留有流量。",
    "FL10-r3": "#28 无文本筛选，15分钟未见日志。保留单次耗时未直接测量，不可把原本推测加强成实测。",
}


def excerpt(text, spans):
    offset = 0
    new = text
    for start, end, word in reversed(spans):
        new = new[:start] + word + new[end:]
    out = []
    for start, end, word in spans:
        line = text.count("\n", 0, start) + 1

        def sample(doc, left, right):
            return doc[
                max(doc.rfind("\n", 0, left) + 1, left - 160) : min(
                    (doc + "\n").index("\n", right), right + 160
                )
            ]

        out.append(
            {
                "line": line,
                "before": text[start:end],
                "after": word,
                "source": sample(text, start, end),
                "revision": sample(new, start + offset, start + offset + len(word)),
            }
        )
        offset += len(word) - (end - start)
    return out


def collect(records, results):
    variants = defaultdict(list)
    status = {}
    for key, (_, _, _, answer, _) in results.items():
        text = records[key[0]][0]
        try:
            spans, new = c.changes(text, answer)
        except ValueError:
            status[key] = "missing" if answer is None else "invalid"
            continue
        status[key] = "edited" if spans else "unchanged"
        if spans:
            variants[key[0], new].append((key, spans))
    return status, variants


def packets(records, variants, reader):
    entries = list(variants)
    rng = random.Random({"u": 70632, "v": 40781}[reader])
    rng.shuffle(entries)
    for i, (case, new) in enumerate(entries, 1):
        tag = f"{reader}{i:02d}"
        original, table, _ = records[case]
        spans = variants[case, new][0][1]
        lines = sorted(line for group in GROUPS.get(case, ()) for line in group)
        item = {
            "id": tag,
            "lines": lines,
            "facts": NOTES.get(case, "只检查新误伤。"),
            "table": table,
            "changes": excerpt(original, spans),
        }
        yield (case, new), item


def prepare(folder, records, variants):
    for reader in "uv":
        dest = folder / reader
        dest.mkdir(parents=True)
        items = []
        for (case, new), item in packets(records, variants, reader):
            h.put(
                dest / (item["id"] + ".json"),
                dict(item, original=records[case][0], revised=new),
            )
            items.append(item)
        h.put(dest / "items.json", items)


CODES = {"clear": "C", "limited": "L", "wrong": "W", "unknown": "U"}
FLAGS = ("kept", "harm", "other")
COLUMNS = (
    "case",
    "arm",
    "repeat",
    "slot",
    "proof",
    "original_json",
    "marked",
    "positions",
    "status",
    "changes",
    "lines_changed",
    "u",
    "v",
    "marked_ok",
    "unmarked_ok",
    "claims_ok",
    "grade",
    "tokens",
    "cached",
    "output",
    "seconds",
)


def read_votes(directory, reader, pack):
    rows = h.get(directory / reader / "votes.json")
    if not isinstance(rows, list) or len(rows) != len(pack):
        raise ValueError("incomplete review")
    votes = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"id", "grades", "basis", *FLAGS}
            or not isinstance(row["id"], str)
            or row["id"] in votes
            or not isinstance(row["grades"], list)
            or any(g not in CODES for g in row["grades"])
            or not isinstance(row["basis"], str)
            or not row["basis"].strip()
            or any(type(row[key]) is not bool for key in FLAGS)
        ):
            raise ValueError("invalid review")
        votes[row["id"]] = row
    output = {}
    if h.get(directory / reader / "items.json") != [x for _, x in pack]:
        raise ValueError("altered review")
    for key, item in pack:
        row = votes.get(item["id"])
        if not row or len(row["grades"]) != len(item["lines"]):
            raise ValueError("missing grades")
        output[key] = (
            "".join(CODES[x] for x in row["grades"])
            + "-"
            + "".join(str(int(row[x])) for x in FLAGS)
        )
    return output


def assess(groups, marked, status, u, v):
    positions = sorted(n for group in groups for n in group)
    if not set(marked).issubset(positions) or len(set(positions)) != len(positions):
        raise ValueError("different target")
    if status != "edited":
        return 0, 0, 0, status
    if not all(
        len(x.split("-")[0]) == len(positions) and len(x.split("-")[1]) == 3
        for x in (u, v)
    ):
        raise ValueError("missing assessment")
    cleared = {n for i, n in enumerate(positions) if u[i] == v[i] == "C"}
    full = sum(set(g) <= cleared for g in groups)
    grade = "unresolved"
    if any(x[-2] == "1" or x[-3] == "0" for x in (u, v)):
        grade = "at_risk"
    elif not groups:
        grade = "unmarked"
    elif full == len(groups) and all(x.endswith("-100") for x in (u, v)):
        grade = "complete"
    elif cleared:
        grade = "partial"
    return len(cleared & set(marked)), len(cleared - set(marked)), full, grade


def rows(directory, records, results):
    status, variants = collect(records, results)
    votes = []
    for reader in "uv":
        pack = list(packets(records, variants, reader))
        for (case, new), item in pack:
            if h.get(directory / reader / (item["id"] + ".json")) != dict(
                item, original=records[case][0], revised=new
            ):
                raise ValueError("altered report")
        votes.append(read_votes(directory, reader, pack))
    yield COLUMNS
    for key, (slot, _, proof, _, usage) in sorted(results.items()):
        case, arm, trial = key
        text, _, hints = records[case]
        marked = sorted(text.count("\n", 0, text.index(m["原话"])) + 1 for m in hints)
        groups = GROUPS.get(case, ())
        positions = sorted(n for group in groups for n in group)
        spans = []
        u = v = ""
        if status[key] == "edited":
            spans, new = c.changes(text, results[key][3])
            u, v = (reader[case, new] for reader in votes)
        changed = sorted(text.count("\n", 0, left) + 1 for left, _, _ in spans)

        def joined(seq):
            return "|".join(map(str, seq))

        yield (
            case,
            arm,
            trial,
            slot,
            proof,
            int(c.structure(text) is not None),
            joined(marked),
            joined(positions),
            status[key],
            len(spans),
            joined(changed),
            u,
            v,
            *assess(groups, marked, status[key], u, v),
            *(
                usage.get(name, "")
                for name in ("tokens", "cached", "output", "seconds")
            ),
        )


if __name__ == "__main__":
    base = Path(sys.argv[1])
    entries, sessions = c.run(base / "semantic106", base / "amend107")
    folder = base / "amend107" / "blind"
    if sys.argv[2:] == ["--prepare"]:
        prepare(folder, entries, collect(entries, sessions)[1])
    else:
        csv.writer(sys.stdout, lineterminator="\n").writerows(
            rows(folder, entries, sessions)
        )
