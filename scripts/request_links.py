"""Audit report-local linkage claims without sharing complete reports or incident IDs."""

from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

from scripts import harness_session, log_source_claims
from triage import clock_evidence, trajectory


def cohort():
    papers = {}
    for key, history, _ in log_source_claims.ordered():
        final = history[-1]
        if (
            final["role"] != "assistant"
            or final.get("tool_calls")
            or not final["content"].strip()
        ):
            raise ValueError("missing final reply")
        papers[key] = final["content"]
        harness_session.safe(papers[key])
    return papers


def deck(papers, reader):
    keys = sorted(papers)
    random.Random(2026123122 + "ab".index(reader)).shuffle(keys)
    return {f"{i:02}": key for i, key in enumerate(keys, 1)}


def pack(path, papers):
    for reader in "ab":
        for i, key in deck(papers, reader).items():
            target = path / reader / str((int(i) - 1) // 8 + 1)
            target.mkdir(parents=True, exist_ok=True)
            with (target / f"{i}.txt").open("x", encoding="utf-8", newline="") as out:
                out.write(papers[key])


def clock_spans(text):
    data, state = trajectory._final_report({"result": text})
    evidence = {}
    n = 0
    if data:
        for i, j, k, _ in clock_evidence._report_quotes(data):
            n += 1
            if k > 1:
                continue
            raw = data["root_causes"][i]["evidence"][j]
            literal = json.dumps(raw, ensure_ascii=False)
            if text.count(literal) != 1:
                raise ValueError("ambiguous evidence")
            start = text.index(literal)
            evidence[f"{i}.{j}"] = (start + 1, start + len(literal) - 1)
    return state, evidence, n


def locate(text, chunk, required):
    if not isinstance(chunk, str) or bool(chunk) != required:
        raise ValueError("missing or extra quote")
    if not chunk:
        return -1, -1
    if not chunk.strip() or len(chunk) > 180 or text.count(chunk) != 1:
        raise ValueError("unbound quote")
    pos = text.index(chunk)
    return pos, pos + len(chunk)


def read_vote(text, record):
    if (
        set(record) != {"id", "note", "grade", "basis", "quote", "decision"}
        or any(not isinstance(v, str) for v in record.values())
        or not record["note"].strip()
    ):
        raise ValueError("bad schema")
    grade, basis = record["grade"], record["basis"]
    if grade not in set("XYHPUNB") or basis not in set("TRKO-"):
        raise ValueError("bad class")
    if grade in {"X", "Y"} and basis == "-":
        raise ValueError("unspecified support")
    quote = locate(text, record["quote"], grade not in {"N", "B"})
    decision = locate(text, record["decision"], grade == "X")
    return (grade, basis, *quote, *decision)


def read(path, papers, reader):
    order = deck(papers, reader)
    found = {}
    for part in range(1, 4):
        directory = path / reader / str(part)
        for line in (
            (directory / "votes.jsonl").read_text(encoding="utf-8-sig").splitlines()
        ):
            item = json.loads(line)
            i = item["id"]
            if i not in order or (int(i) - 1) // 8 + 1 != part or order[i] in found:
                raise ValueError("misplaced or duplicate id")
            key = order[i]
            paper = papers[key]
            if (directory / f"{i}.txt").read_bytes() != paper.encode():
                raise ValueError("changed final")
            found[key] = read_vote(paper, item)
    if found.keys() != papers.keys():
        raise ValueError("incomplete deck")
    return found


def overlaps(a, b):
    return max(a[0], b[0]) < min(a[1], b[1])


# Case judgments, not an automatic classifier. The clock reference denotes the same event,
# even if picked in prose. Do not infer such identity just from overlapping character offsets.
REVIEW = {
    "FL02-r1": ("different", ""),
    "FL02-r2": ("different", ""),
    "FL02-r3": ("segment", "0.0"),
    "FL03-r1": ("different", ""),
    "FL03-r2": ("segment", ""),
    "FL03-r3": ("segment", "0.2"),
    "FL04-r1": ("segment", ""),
    "FL04-r2": ("different", ""),
    "FL04-r3": ("segment", ""),
    "FL05-r2": ("rollout", "0.5"),
    "FL07-r1": ("segment", ""),
    "FL07-r2": ("claimed_key", "0.5"),
    "FL07-r3": ("segment", "0.0"),
    "FL09-r2": ("shared_error", ""),
    "FL10-r1": ("segment", "0.1"),
    "FL10-r2": ("spacing", "0.5"),
    "FL10-r3": ("segment", "0.1"),
}


def report(path):
    papers = cohort()
    a, b = [read(path, papers, r) for r in "ab"]
    results = []
    for run, text in sorted(papers.items()):
        state, evidence, counts = clock_spans(text)
        votes = a[run], b[run]
        tag, location = REVIEW.get(run, ("other", ""))
        if (tag != "other") != all(v[0] == "X" for v in votes) or (
            location and location not in evidence
        ):
            raise ValueError("review and marked text disagree")
        candidates = [
            any(overlaps(vote[2:4], span) for span in evidence.values())
            for vote in votes
        ]
        results.append(
            (
                run,
                state,
                len(evidence),
                counts,
                *a[run],
                *b[run],
                int(overlaps(a[run][2:4], b[run][2:4])),
                *map(int, candidates),
                tag,
                location,
            )
        )
    if (
        sum(row[1] == "complete" for row in results),
        sum(row[2] for row in results),
        sum(row[3] for row in results),
    ) != (20, 26, 51):
        raise ValueError("reference set changed")
    return results


HEADER = (
    "run",
    "parse",
    "items",
    "clocks",
    *(
        f"{r}_{k}"
        for r in "ab"
        for k in ("grade", "basis", "start", "end", "decision_start", "decision_end")
    ),
    "overlap",
    "in_clock_a",
    "in_clock_b",
    "review",
    "clock_field",
)


def emit(path):
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows(report(path))


if __name__ == "__main__":
    if sys.argv[1] == "pack":
        pack(Path(sys.argv[2]), cohort())
    elif sys.argv[1] == "report":
        emit(Path(sys.argv[2]))
    else:
        raise SystemExit("pack or report plus private path")
