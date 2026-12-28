"""Offline projection of immutable FL text into the alert receiver's conclusion."""

from __future__ import annotations

import copy
import csv
import json
import random
from pathlib import Path

from scripts import alert_receiver as receiver
from scripts import contrary_edit as edits
from scripts import harness_session as h
from triage.holmes_io import json_fence


def require(ok):
    if not ok:
        raise ValueError("unverified alert projection")


def display(text, obj):
    require(obj and receiver.parse_answer(text, strict=True) == obj)
    output = receiver.render_report(
        {
            "cluster": "lab",
            "incident": "replay",
            "namespace": "boutique",
            "alerts": [],
            "analysis": text,
            "answer": obj,
        }
    )
    before, sep, rest = output.partition("\n## 结论\n")
    require(sep and "## Agent 的完整回答" not in before)
    block, sep, raw = rest.partition("\n\n## Agent 的完整回答\n\n")
    require(sep and raw == text + "\n")
    for cause in obj["root_causes"]:
        cells = [
            str(cause.get(k, "")).replace("|", "/").replace("\n", " ")
            for k in ("role", "object", "mechanism", "cause", "confidence")
        ]
        require(block.split("\n").count("| " + " | ".join(cells) + " |") == 1)
    if obj.get("explanation"):
        require(block.endswith("一句话：" + obj["explanation"]))
    return block


def replay(original, obj):
    fence = json_fence(original)
    if fence is None:
        require(original.strip().startswith("{"))
        return h.encode(obj)
    return original[: fence.body_start] + h.encode(obj) + original[fence.body_end :]


def preview(changes, detail):
    note = "\n\n### 待核修订\n原摘要未同步，请核对以下字段。"
    for change in changes:
        note += f"\n\n根因 {change['root'] + 1} 的 " + change["field"] + " 已修订。"
        if detail:
            note += "\n\n    " + h.encode(change["new"]).replace(
                "\u2028", r"\u2028"
            ).replace("\u2029", r"\u2029")
    return note


def projection(body, changes):
    source = receiver.parse_answer(body, strict=True)
    original = display(body, source)
    new = copy.deepcopy(source)
    before = []
    direct = []
    seen = set()
    for change in changes:
        i, name = change["root"], change["field"]
        require(
            type(i) is int
            and 0 <= i < len(source["root_causes"])
            and (i, name) not in seen
        )
        seen.add((i, name))
        dst, key = edits.field(new["root_causes"][i], name)
        old = dst[key]
        require(old != change["new"])
        before.append(old)
        dst[key] = change["new"]
        direct.append(
            name == "cause"
            and old.replace("|", "/").replace("\n", " ")
            != dst[key].replace("|", "/").replace("\n", " ")
        )
    rendered = display(replay(body, new), new)
    require((original != rendered) == any(direct))
    info = {
        "conclusion": rendered,
        "fields": [
            dict(v, old=start) for v, start in zip(changes, before, strict=True)
        ],
    }
    h.safe(h.encode(info))
    short = preview(changes, False)
    long = preview(changes, True)
    require(
        [json.loads(s[4:]) for s in long.split("\n") if s.startswith("    ")]
        == [v["new"] for v in changes]
    )
    return info, "".join(str(int(v)) for v in direct), len(short), len(long)


def collect(previous, archive):
    results = edits.evaluate(previous, archive)
    with (edits.c.ROOT / "CONTRARY_EDIT.csv").open(encoding="utf8", newline="") as f:
        expected = list(csv.reader(f))[1:]
    require(
        [list(map(str, row)) for row, _ in results]
        == [v[: len(edits.FIELDS)] for v in expected]
    )
    papers, _ = edits.c.corpus()
    for raw in papers.values():
        obj = receiver.parse_answer(raw, strict=True)
        require(display(raw, obj) == display(replay(raw, obj), obj))
    records = {}
    for row, material in results:
        if material is not None:
            require(row[5] not in records and material["original"] == papers[row[0]])
            records[row[5]] = projection(material["original"], material["changes"])
    require(len(records) == 9)
    return records


def group(records, reader):
    order = sorted(records)
    random.Random(2026122993 + "AB".index(reader)).shuffle(order)
    return {f"{n:02}": key for n, key in enumerate(order, 1)}


def pack(folder, records):
    folder.mkdir()
    for reader in "AB":
        path = folder / reader
        path.mkdir()
        for name, key in group(records, reader).items():
            (path / (name + ".json")).write_bytes(
                h.encode(records[key][0]).encode("utf8")
            )


def bind(folder, records, reader):
    mapping = group(records, reader)
    bound = {}
    for line in (folder / reader / "votes.jsonl").read_text("utf-8-sig").splitlines():
        entry = json.loads(line)
        ident = entry["id"]
        key = mapping[ident]
        original = records[key][0]
        require(
            key not in bound
            and (folder / reader / (ident + ".json")).read_bytes()
            == h.encode(original).encode("utf8")
        )
        block = original["conclusion"]
        items = entry["items"]
        require(len(items) == len(original["fields"]))
        rows = []
        for v in items:
            x, old, quote = v["level"], v["old"], v["quote"]
            require(
                x in {"F", "P", "N", "U"}
                and old in {"Y", "N", "U"}
                and v["why"].strip()
            )
            if old == "Y":
                require(
                    quote.strip()
                    and block.find(quote) >= 0
                    and block.find(quote) == block.rfind(quote)
                )
                rows.append((x, old, block.find(quote), len(quote)))
            else:
                require(quote == "")
                rows.append((x, old, -1, 0))
        bound[key] = rows
    require(bound.keys() == records.keys())
    return bound


HEAD = (
    "run",
    "arm",
    "screened",
    "root",
    "field",
    "direct",
    "conclusion_chars",
    "notice_chars",
    "quote_chars",
    *(r + "_" + k for r in "ab" for k in ("coverage", "strong", "position", "size")),
)


def public(folder, records):
    a, b = [bind(folder, records, owner) for owner in "AB"]
    with (edits.c.ROOT / "CONTRARY_EDIT.csv").open(encoding="utf8", newline="") as f:
        for entry in csv.DictReader(f):
            key = entry["edit_id"]
            if not key:
                continue
            obj, visible, notice, length = records[key]
            for field, hit, one, two in zip(
                obj["fields"], visible, a[key], b[key], strict=True
            ):
                yield (
                    entry["run"],
                    entry["arm"],
                    entry["screened"],
                    field["root"],
                    field["field"],
                    hit,
                    len(obj["conclusion"]),
                    notice,
                    length,
                    *one,
                    *two,
                )


if __name__ == "__main__":
    import sys

    csv.writer(sys.stdout, lineterminator="\n").writerows(
        [
            HEAD,
            *public(Path(sys.argv[3]), collect(Path(sys.argv[1]), Path(sys.argv[2]))),
        ]
    )
