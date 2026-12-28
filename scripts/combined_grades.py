"""Two blinded readers, one score per session and issue. Never publish raw handoffs."""

import csv
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

from scripts import combined_handoff as d
from scripts import harness_session as h

TOPICS = "RP"
KINDS = ("passages", "reasons")
HEAD = (
    "session",
    "mode",
    "arm",
    "trial",
    "topic",
    "events",
    "status",
    "tokens",
    "cached",
    "output",
    "seconds",
    "valid",
    "memo_chars",
    "characters",
    "issues",
    "d1",
    "d2",
    "d3",
    "final",
    "first",
    "declared",
    "quoted",
    "explained",
    "d3_complete",
    "final_complete",
    "full",
    "protected_loss",
    "u",
    "v",
)


def texts(results, reader, kind):
    pool = defaultdict(list)
    for slot, (answer, _) in sorted(results.items()):
        if not answer:
            continue
        if kind == "passages":
            for i, txt in enumerate(answer["versions"]):
                pool[txt].append((slot, i))
        for i, item in enumerate(answer["issues"]):
            txt = item["quote" if kind == "passages" else "reason"]
            if txt.strip():
                pool[txt].append((slot, 4 + i))
    keys = sorted(pool)
    random.Random(202612310800 + 10 * "uv".index(reader) + KINDS.index(kind)).shuffle(
        keys
    )
    return {f"{kind[0]}{i:03}": (txt, pool[txt]) for i, txt in enumerate(keys, 1)}


def sheet(pool):
    return [{"id": key, "text": pair[0]} for key, pair in pool.items()]


def prepare(folder, results):
    for reader in "uv":
        target = folder / reader
        target.mkdir(parents=True)
        for kind in KINDS:
            h.put(target / f"{kind}.json", sheet(texts(results, reader, kind)))


def read(folder, results, reader):
    target = folder / reader
    response = h.get(target / "votes.json")
    if not isinstance(response, dict) or set(response) != set(KINDS):
        raise ValueError("invalid submission")
    out = {}
    for kind in KINDS:
        pool = texts(results, reader, kind)
        if h.get(target / f"{kind}.json") != sheet(pool):
            raise ValueError("different packet")
        if not isinstance(response[kind], list):
            raise TypeError("missing list")
        entries = {}
        for vote in response[kind]:
            if (
                not isinstance(vote, list)
                or not all(isinstance(x, str) and x.strip() for x in vote)
                or len(vote) != (4 if kind == "passages" else 3)
                or vote[0] not in pool
            ):
                raise ValueError("incomplete or duplicate read")
            labels = vote[1:-1]
            rx = r"[WCFHO][01]{2}" if kind == "passages" else "[RPBN]"
            if not all(re.fullmatch(rx, k) for k in labels):
                raise ValueError("invalid tag")
            for ref in pool.pop(vote[0])[1]:
                entries[ref] = tuple(labels)
        if pool:
            raise ValueError("missing entry")
        out[kind] = entries
    return out


def codes(reader, slot, topic, count):
    passages = reader["passages"]
    ix = TOPICS.index(topic)
    marks = [passages[slot, i][ix] for i in range(4)]
    quotes = [passages.get((slot, i + 4), ("O00", "O00"))[ix] for i in range(count)]
    reasons = [reader["reasons"].get((slot, i + 4), ("N",))[0] for i in range(count)]
    return marks, quotes, reasons


def agreed(x, y):
    return "".join(a if a == b else "?" for a, b in zip(x, y, strict=True))


def first_error(left, right):
    for i, (a, b) in enumerate(zip(left[:2], right[:2], strict=True), 1):
        if a[0] == b[0] == "W":
            return i
        if a[0] == "W" or b[0] == "W":
            return -1
    return 0


def details(vote):
    return "|".join("".join(xs) or "-" for xs in vote)


def assess(answer, left, right, topic):
    # Never credit a correct step number on an unrelated issue as a localization.
    a, aq, ar = left
    b, bq, br = right
    notes = [agreed(x, y) for x, y in zip(a, b, strict=True)]
    if len(notes) != 4 or not all(
        len(v) == len(answer["issues"]) for v in (aq, bq, ar, br)
    ):
        raise ValueError("unaligned votes")
    first = first_error(a, b)
    chosen = [
        i
        for i, obj in enumerate(answer["issues"])
        if obj["first"] == first and first > 0
    ]
    relevant = [i for i in chosen if all(rr[i] in (topic, "B") for rr in (ar, br))]
    quoted = [
        i
        for i in chosen
        if answer["issues"][i]["exact"] and aq[i][0] == bq[i][0] == "W"
    ]
    explained = bool(set(relevant) & set(quoted))

    def complete(i):
        return notes[i] == "F11" and len(answer["versions"][i]) <= 360

    loss = notes[1][0] in "FC" and (a[3][0] not in "FC" or b[3][0] not in "FC")
    return (
        *notes,
        first,
        int(bool(relevant)),
        int(bool(quoted)),
        int(explained),
        int(complete(2)),
        int(complete(3)),
        int(explained and complete(3)),
        int(loss),
        details(left),
        details(right),
    )


def rows(folder, results):
    design = d.design()
    if results.keys() != design.keys():
        raise ValueError("different cohort")
    readers = [read(folder, results, r) for r in "uv"]
    yield HEAD
    for slot, cell in design.items():
        answer, proof = results[slot]
        for topic in TOPICS:
            first = (
                slot,
                *cell,
                topic,
                proof["events"],
                proof["status"],
                *(
                    proof["usage"].get(name, "")
                    for name in ("tokens", "cached", "output", "seconds")
                ),
                int(answer is not None),
            )
            if not answer:
                yield (*first, *([""] * (len(HEAD) - len(first))))
                continue
            issues = answer["issues"]
            meta = (
                len(answer["memo"]),
                "|".join(str(len(t)) for t in answer["versions"]),
                "|".join(
                    str(v["first"]) + ("+" if v["exact"] else "-") for v in issues
                ),
            )
            left, right = [codes(r, slot, topic, len(issues)) for r in readers]
            yield (*first, *meta, *assess(answer, left, right, topic))


if __name__ == "__main__":
    root = Path(sys.argv[1])
    sessions = d.run(root)
    if sys.argv[2:] == ["--prepare"]:
        prepare(root / "blind", sessions)
    else:
        csv.writer(sys.stdout, lineterminator="\n").writerows(
            rows(root / "blind", sessions)
        )
