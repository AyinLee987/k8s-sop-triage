"""R148. Count distinct handoff prompts and retain the mapping to repeated windows."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from scripts import cart_probe_handoff as t
from scripts import harness_session as h

FILE = Path(__file__).resolve().parents[1] / "docs" / "CART_PROBE_HANDOFF.json"


def identity(page, draft=None):
    prompt = t.prompt(page, draft)
    shape = t.REVIEW if draft else t.SHAPE
    key = h.digest([h.EXECUTOR, prompt, shape, None])
    return prompt, shape, key


def read_one(folder, page, draft=None):
    prompt, shape, key = identity(page, draft)
    entry = h.get(folder / "session.json")
    args = {"prompt": prompt, "model": h.EXECUTOR, "input_hash": key}
    receipt = h.decode((folder / "events.jsonl").read_bytes(), folder, False)
    elapsed = h.get(folder / "completed.json")["elapsed"]
    # The CLI exit and the end of local event decoding are timed separately.
    # Report only the former, as it is persisted before the events are decoded.
    decoded = entry.get("seconds")
    if (
        type(elapsed) not in (int, float)
        or type(decoded) not in (int, float)
        or not 0 < elapsed <= decoded <= 300
    ):
        raise ValueError("invalid session clock order")
    expected = {
        **receipt,
        "model": h.EXECUTOR,
        "effort": "high",
        "input_hash": key,
        "seconds": decoded,
    }
    if (
        args != h.get(folder / "input.json")
        or shape != h.get(folder / "schema.json")
        or expected != entry
        or receipt["reads"]
    ):
        raise ValueError("changed session")
    t.validate(entry["result"], review=draft is not None)
    return {"input": key, "seconds": elapsed, "answer": entry["result"]}


def collect(folder, notes, *, follow=False):
    rows = []
    keys = set()
    for i, job in enumerate(t.batch(), 1):
        page = job["page"]
        record = {"id": i, "source": [list(s) for s in job["sources"]]}
        for arm in "ABC" if follow else "A":
            stem = f"{i:02}-{arm}"
            keys.add(stem)
            draft = record["A"]["answer"] if arm == "C" else None
            one = read_one(folder / stem, page, draft)
            record[arm] = {**one, "contradiction": notes[stem]}
        rows.append(record)
    if keys != set(notes) or keys != {
        p.parent.name for p in folder.glob("*/session.json")
    }:
        raise ValueError("unmatched notes or sessions")
    return rows


def _mark(page, row, draft=None):
    if type(row) is not dict or set(row) != {
        "input",
        "seconds",
        "answer",
        "contradiction",
    }:
        raise ValueError("unexpected run fields")
    if (
        identity(page, draft)[2] != row["input"]
        or type(row["seconds"]) not in (int, float)
        or not 0 < row["seconds"] <= 300
    ):
        raise ValueError("wrong input or time")
    return t.score(
        page,
        row["answer"],
        contradiction=row["contradiction"],
        review=draft is not None,
    )


def summarize(rows):
    tasks = t.batch()
    if (
        type(rows) is not list
        or len(rows) != len(tasks)
        or not rows
        or not all(type(row) is dict for row in rows)
    ):
        raise ValueError("expected one row per distinct input")
    follow = "C" in rows[0]
    arms = "ABC" if follow else "A"
    total = Counter()
    for i, (job, row) in enumerate(zip(tasks, rows, strict=True), 1):
        if (
            row.keys() != {"id", "source", *arms}
            or type(row["id"]) is not int
            or row["id"] != i
            or h.encode(row["source"]) != h.encode(job["sources"])
        ):
            raise ValueError("changed source mapping")
        page = job["page"]
        first = _mark(page, row["A"])
        bad = bool(first["errors"])
        total["initial_errors"] += bad
        total["action_agreement"] += first["action_match"]
        total["comparison_errors"] += "comparison" in first["errors"]
        total["first_" + first["first"]] += 1
        total["seconds"] += row["A"]["seconds"]
        if follow:
            for arm in "BC":
                rec = row[arm]
                final = _mark(page, rec, row["A"]["answer"] if arm == "C" else None)
                clean = not final["errors"]
                total["seconds"] += rec["seconds"]
                total[arm + "_fixed"] += bad and clean
                total[arm + "_lost"] += not (bad or clean)
                total[arm + "_clean"] += clean
                if arm == "C":
                    reported = rec["answer"]["first"]
                    total["localized"] += bad and reported == first["first"]
                    total["localized_and_fixed"] += (
                        bad and reported == first["first"] and clean
                    )
                    total["false_alarm"] += not bad and reported != "none"
    if follow != bool(total["initial_errors"]):
        raise ValueError("review all inputs iff a first draft failed")
    total["prompts"] = len(tasks)
    total["sessions"] = len(tasks) * len(arms)
    total["seconds"] = round(total["seconds"], 2)
    return dict(total)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--private", type=Path)
    args = parser.parse_args()
    rows = h.get(FILE)
    counts = summarize(rows)
    if args.private:
        follow = "C" in rows[0]
        notes = {
            f"{r['id']:02}-{a}": r[a]["contradiction"]
            for r in rows
            for a in ("ABC" if follow else "A")
        }
        if h.encode(rows) != h.encode(collect(args.private, notes, follow=follow)):
            raise ValueError("receipt mismatch")
    print(h.encode(counts))


if __name__ == "__main__":
    main()
