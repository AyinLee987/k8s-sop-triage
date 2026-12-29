"""R145. Separate source-level group membership from locating the original exclusion."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median

from scripts import exclusion_line_lookup as lookup
from scripts import harness_session as h
from scripts import health_locator_eval as prior
from scripts import health_locator_trial as cohort

OUTPUT = prior.OUTPUT.with_name("EXCLUSION_LOOKUP.json")


def validate(v, groups):
    integers = [n for k in ("same", "name", "unsure") for n in v[k]]
    if (
        not v["basis"].strip()
        or len(integers) != len(set(integers))
        or any(type(n) is not int or not 1 <= n <= len(groups) for n in integers)
        or set(v["services"]) != {str(n) for n in v["same"]}
    ):
        raise ValueError("invalid group annotation")
    for n in v["same"]:
        entries = v["services"][str(n)]
        if not entries or any(s not in lookup.trajectory.SERVICES for s in entries):
            raise ValueError("unrecognized service")


def candidates(papers):
    """Freeze all ranked lists before joining any labels."""
    for i, paper in papers.items():
        status, groups, lines = lookup.read(paper)
        ranked = [
            {m: lookup.retrieve(g, lines, m) for m in lookup.MODES} for g in groups
        ]
        yield i, status, groups, ranked


def join(answers, group_no):
    if not answers:
        return {}

    def vote(row):
        return next(
            (t for t in ("same", "name", "unsure") if group_no in row[t]), "none"
        )

    fields = [vote(x) for x in answers]
    agreed = set()
    if fields == ["same", "same"]:
        agreed = set(answers[0]["services"][str(group_no)]) & set(
            answers[1]["services"][str(group_no)]
        )
    return {"a": fields[0], "b": fields[1], "agreed": sorted(agreed)}


def extract(parent, home):
    papers = cohort.frozen(parent)
    runs = list(candidates(papers))
    labels = prior.annotations()
    key = h.get(home.with_name(home.name + "-key.json"))
    readers = [
        json.loads(
            home.with_name(home.name + "-" + r + ".json").read_text(
                encoding="utf-8-sig"
            )
        )
        for r in "ab"
    ]
    wanted = {i for i, p in labels.items() if prior.kind(p) == "positive"}
    if (
        set(key.values()) != wanted
        or len(key) != len(wanted)
        or any(set(r) != set(key) for r in readers)
    ):
        raise ValueError("unknown mapping cohort")
    index = {i: k for k, i in key.items()}
    results = []
    for i, status, groups, ranked in runs:
        answers = []
        if i in index:
            token = index[i]
            packet = h.get(home / (token + ".json"))
            if packet["groups"] != {
                str(j): {k: g[k] for k in ("object", "why")}
                for j, g in enumerate(groups, 1)
            }:
                raise ValueError("wrong packet")
            if len(packet["references"]) != 2 or any(
                h.digest(o["quote"]) != r["anchor"]
                for o, r in zip(packet["references"], labels[i], strict=True)
            ):
                raise ValueError("wrong reference")
            for reader in readers:
                validate(reader[token], groups)
                answers.append(reader[token])
        data = {"id": i, "status": status, "groups": []}
        for j, (group, ranking) in enumerate(zip(groups, ranked, strict=True), 1):
            obj = {
                "n": j,
                "names": sorted(lookup.names(group["object"])),
                **join(answers, j),
            }
            for mode in lookup.MODES:
                obj[mode] = [
                    [line.turn, line.start, line.size, sorted(names)]
                    for line, names, _ in ranking[mode]
                ]
            data["groups"].append(obj)
        results.append(data)
    return results


def score(r, pair, mode):
    lines = set()
    found = {}
    mapped = set()
    for j, g in enumerate(r["groups"], 1):
        if (
            g["n"] != j
            or not set(g["names"]) <= lookup.trajectory.SERVICES
            or len(g[mode]) > 3
        ):
            raise ValueError("unexpected group")
        if prior.kind(pair) == "positive":
            if (
                any(g[s] not in {"same", "name", "unsure", "none"} for s in "ab")
                or (g["agreed"] and (g["a"] != "same" or g["b"] != "same"))
                or not set(g["agreed"]) <= lookup.trajectory.SERVICES
            ):
                raise ValueError("bad mapping")
            mapped.update(g["agreed"])
        elif "agreed" in g:
            raise ValueError("unlabelled case")
        for rank, (turn, start, size, names) in enumerate(g[mode], 1):
            if (
                type(turn) is not int
                or turn < 1
                or type(start) is not int
                or start < 0
                or type(size) is not int
                or size <= 0
                or not names
                or not set(names) <= set(g["names"])
            ):
                raise ValueError("out of scope excerpt")
            lines.add((turn, start, size))
            for service in set(names) & set(g.get("agreed", [])):
                if all(
                    turn == int(p["turn"]) and prior.intersects(start, size, p)
                    for p in pair
                ):
                    found[service] = min(rank, found.get(service, 4))
    return {
        "read": len(lines),
        "ranks": found,
        "eligible": sorted(mapped),
        "matched": ("productcatalogservice" in found if r["id"] == 12 else bool(found)),
    }


def summary(rows):
    labels = prior.annotations()
    if [x["id"] for x in rows] != list(range(1, 25)):
        raise ValueError("unexpected cohort")
    for r in rows:
        if r["status"] not in ("complete", "nonfinal", "malformed") or (
            r["status"] != "complete" and r["groups"]
        ):
            raise ValueError("unusable decision")
    result = {}
    for m in lookup.MODES:
        per = [score(r, labels[r["id"]], m) for r in rows]
        reads = [p["read"] for p in per]
        result[m] = {
            "hits": [i for i, v in enumerate(per, 1) if v["matched"]],
            "catalog": per[11]["ranks"].get("productcatalogservice"),
            "median": median(reads),
            "total": sum(reads),
            "max": max(reads),
            "reads": reads,
        }
    for prev, cur in ("AB", "BC"):
        a, b = result[prev], result[cur]
        gain = set(b["hits"]) - set(a["hits"])
        loss = set(a["hits"]) - set(b["hits"])
        result[prev + cur] = {
            "gained": sorted(gain),
            "lost": sorted(loss),
            "larger": sum(x < y for x, y in zip(a["reads"], b["reads"], strict=True)),
            "smaller": sum(x > y for x, y in zip(a["reads"], b["reads"], strict=True)),
            "keep": bool(gain - {12}) and not loss and b["median"] <= a["median"],
        }
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--private", type=Path, nargs=2, metavar=("OLD", "MAP"))
    args = cli.parse_args()
    rows = extract(*args.private) if args.private else h.get(OUTPUT)
    print(json.dumps(summary(rows)))


if __name__ == "__main__":
    main()
