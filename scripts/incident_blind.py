"""Rebuild the evidence available at each public handoff without opening the retrospective."""

from __future__ import annotations

import random
import re

from scripts import harness_session as h
from scripts import incident_run as run

KEYS = ("01", "02", "03", "04")
LABELS = ("J", "M", "R", "Y")
require = run.require


def mapping():
    keys = list(KEYS)
    random.Random(20261229133).shuffle(keys)
    return dict(zip(LABELS, keys, strict=True))


def checked(folder, expected, *, paged=False):
    public = h.get(folder / "public.json")
    source = h.get(folder / "source.json")
    require(source == expected)
    require(
        h.digest(
            [
                source,
                run.prompt_for(source, paged),
                run.cli(folder, paged=True) if paged else run.cli(folder),
            ]
        )
        == public["signature"]
    )
    events = public["events"]
    require("final" not in events)
    pairs = list(run.reader.replay(folder, source, paged=paged))
    rows = [row for row, _ in pairs]
    # Presence of a retrospective was checked by the runner. Never expose the text
    # while selecting evidence. A failed run is ineligible even if both drafts exist.
    require(not public["assessment"]["issues"])
    require(
        public["assessment"]
        == run.assessment(
            rows, {**events, "final": "sealed"}, public["ms"], public["code"]
        )
    )
    numbered = [r["batch"] for r in events["calls"]]
    require(len(numbered) == len(pairs))
    return [
        (row, text, batch) for (row, text), batch in zip(pairs, numbered, strict=True)
    ]


def selection(pairs, stage):
    """Present all earlier reads for findings and only the delta for the report."""
    require(stage in run.reader.STAGES)
    offset = 0
    output = []
    for row, body, batch in pairs:
        if row["tool"] == "handoff":
            if not row["ok"]:
                continue
            if row["arguments"]["stage"] == stage:
                require(all(x["batch"] < batch for x, _ in output))
                return row["arguments"]["text"], output
            require(stage == "report" and not offset)
            offset = row["issued"]
            output = []
        else:
            require(row["tool"] == "inspect")
            item = {k: row[k] for k in ("issued", "arguments", "ok", "size", "lines")}
            output.append(({**item, "batch": batch}, body))
    raise ValueError("missing handoff")


def write(path, text):
    with path.open("xb") as stream:
        stream.write(text.encode())


def export(home, tickets, name, stage, *, paged=False):
    root = home / stage
    require(stage in run.reader.STAGES and not root.exists())
    if stage == "report":
        for key in ("a", "b"):
            require((home / f"findings-{key}.json").is_file())
    source = run.alias_objects(h.get(tickets))
    run.validate(source)
    checked_runs = {}
    withheld = []
    for label, key in mapping().items():
        if h.get(name / key / "public.json")["assessment"]["issues"]:
            withheld.append(label)
            continue
        pairs = checked(name / key, source, paged=paged)
        checked_runs[label] = selection(pairs, stage)
    require(checked_runs)
    root.mkdir()
    if stage == "findings":
        write(root / "ticket.txt", run.prompt_for(source, paged))
    else:
        require(
            {x.name for x in (home / "findings").iterdir() if x.is_dir()}
            == checked_runs.keys()
        )
    for label, (text, reads) in checked_runs.items():
        dest = root / label
        dest.mkdir()
        write(dest / "text.txt", text)
        h.put(dest / "calls.json", [row for row, _ in reads])
        for row, body in reads:
            write(dest / f"{row['issued']:02}.txt", body)
    return withheld


def lock(home, stage, key, review):
    require(stage in run.reader.STAGES and key in ("a", "b"))
    root = home / stage
    require(
        review.keys() == {x.name for x in root.iterdir() if x.is_dir()} <= set(LABELS)
    )
    for label, notes in review.items():
        draft = (root / label / "text.txt").read_bytes().decode()
        require(isinstance(notes, list))
        for item in notes:
            require(item.keys() == {"class", "quote", "basis", "impact", "source"})
            require(item["class"] in ("material", "other", "uncertain"))
            require(all(isinstance(x, str) and x.strip() for x in item.values()))
            require(item["quote"] in draft and len(item["quote"]) >= 4)
            require(re.fullmatch(r"(?:ticket|none|\d+(?:,\d+)*)", item["source"]))
            if item["source"] not in ("ticket", "none"):
                reads = h.get(root / label / "calls.json")
                if stage == "report":
                    reads += h.get(home / "findings" / label / "calls.json")
                require(
                    set(map(int, item["source"].split(",")))
                    <= {r["issued"] for r in reads}
                )
    h.safe(h.encode(review))
    h.put(home / f"{stage}-{key}.json", review)


def open_reviews(home, name, *, paged=False):
    """Release only when both blind readers have locked both stages."""
    for stage in run.reader.STAGES:
        for key in ("a", "b"):
            require((home / f"{stage}-{key}.json").is_file())
    result = {}
    for label, k in mapping().items():
        if not (home / "report" / label).is_dir():
            continue
        folder = name / k
        answer = h.get(folder / "retrospective.json")["answer"]
        public = h.get(folder / "public.json")
        rows = [
            r
            for r, _ in run.reader.replay(
                folder, h.get(folder / "source.json"), paged=paged
            )
        ]
        require(h.digest([rows, public["events"], answer]) == public["lock"])
        require(
            run.assessment(
                rows,
                {**public["events"], "final": answer},
                public["ms"],
                public["code"],
            )
            == public["assessment"]
        )
        result[label] = answer
    return result
