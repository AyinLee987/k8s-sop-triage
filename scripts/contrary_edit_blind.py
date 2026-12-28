"""Blind the changed reports, independently of private model reasoning and costs."""

from __future__ import annotations

import json
import random

from scripts.harness_session import digest, encode


def shuffled(data, reader):
    samples = {}
    for row, material in data:
        if material is not None:
            if row[3] != "edited" or digest(material) != row[5]:
                raise ValueError("material changed")
            samples[row[5]] = material
    order = sorted(samples)
    random.Random(2026122992 + "AB".index(reader)).shuffle(order)
    return {f"{i:02}": samples[k] for i, k in enumerate(order, 1)}


def pack(data, folder):
    if len(data) != 23 or any(r[3] == "missing" for r, _ in data):
        raise ValueError("collection incomplete")
    folder.mkdir()
    for owner in "AB":
        arm = folder / owner
        arm.mkdir()
        for name, obj in shuffled(data, owner).items():
            (arm / (name + ".json")).write_bytes(encode(obj).encode("utf8"))


def bind(data, folder, reader):
    d = folder / reader
    expected = shuffled(data, reader)
    observed = {}
    for line in (d / "votes.jsonl").read_text("utf-8-sig").splitlines():
        vote = json.loads(line)
        ident = vote["id"]
        obj = expected[ident]
        if (d / (ident + ".json")).read_bytes() != encode(obj).encode("utf8"):
            raise ValueError("changed material")
        key = digest(obj)
        if key in observed or type(vote["harm"]) is not bool or not vote["why"].strip():
            raise ValueError("invalid judgment")
        fields = vote["changes"]
        if (
            not isinstance(fields, list)
            or len(fields) != len(obj["changes"])
            or any(v not in {"F", "L", "R", "H", "U"} for v in fields)
        ):
            raise ValueError("per-field rating")
        if "H" in fields and not vote["harm"]:
            raise ValueError("unacknowledged harm")
        observed[key] = vote
    if len(observed) != len(expected):
        raise ValueError("missing judgment")
    return observed


def public(data, folder):
    a, b = (bind(data, folder, r) for r in "AB")
    for row, material in data:
        if material is None:
            yield (*row, "", "", "", "", "")
            continue
        ka, kb = a[row[5]], b[row[5]]
        changes = material["changes"]
        fields = "|".join(f"{x['root']}.{x['field']}" for x in changes)
        yield (
            *row,
            fields,
            "".join(ka["changes"]),
            "".join(kb["changes"]),
            int(ka["harm"]),
            int(kb["harm"]),
        )


if __name__ == "__main__":
    import argparse
    import csv
    import sys
    from pathlib import Path

    from scripts.contrary_edit import FIELDS, evaluate

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("blind", type=Path)
    args = parser.parse_args()
    inputs = evaluate(args.previous, args.archive)
    header = (*FIELDS, "changed_fields", "reader_a", "reader_b", "harm_a", "harm_b")
    csv.writer(sys.stdout, lineterminator="\n").writerows(
        [header, *public(inputs, args.blind)]
    )
