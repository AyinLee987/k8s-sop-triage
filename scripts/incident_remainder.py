"""R278. Can the remaining read calls still cover a set of frozen log lines?

The oracle sees the snapshot. This measures request capacity only, not the
agent's knowledge, time to respond, or the evidence needed for a diagnosis.
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from itertools import islice
from pathlib import Path

from scripts import incident_blind as blind
from scripts import incident_retry_coverage as prior

h, reader, coverage = blind.h, prior.reader, prior.coverage
pages = coverage.pages
ROOT = Path(__file__).resolve().parents[1] / "docs"
DOC = ROOT / "INCIDENT_REMAINDER.json"
SOURCE = "7f83d036b1ad37de2202e2a75b302aad10ff3e20a9b1b76101b5474ae35a457d"
DIGEST = "e77d300fb9bacc54f7a04432dc6ad562f753678a169617c2aeec9096f93c1954"


def need(ok):
    if not ok:
        raise ValueError("unverified coverage replay")


def sources(root):
    corpus = root / "case139" / "corpus.json"
    actors = (root / "cases140").resolve()
    source = blind.run.alias_objects(h.get(corpus))
    blind.run.validate(source)
    need(
        h.digest(source) == SOURCE
        and reader.LIMIT == 32
        and pages.LIMIT_BYTES == 480000
    )
    old = list(
        csv.DictReader(
            io.StringIO((ROOT / "SLOW_HANDOFF.csv").read_text(encoding="utf8"))
        )
    )
    result = {}
    for label, key in blind.mapping().items():
        folder = actors / key
        # Rebuild the signed historical argv as data. Never invoke the CLI.
        args = blind.run.cli(folder, paged=True)
        args[0] = args[0].replace(
            "OpenAI.Codex_26.1218.14179.0_", "OpenAI.Codex_26.1218.6710.0_"
        )
        public = h.get(folder / "public.json")
        need(h.get(folder / "source.json") == source)
        need(
            h.digest([source, blind.run.prompt_for(source, True), args])
            == public["signature"]
        )
        records = [row for row in old if row["label"] == label]
        if label == "M":
            need(
                public["assessment"]["issues"]
                and [r["stage"] for r in records] == ["excluded"]
            )
            rows, gaps = prior.audit(corpus, folder)
            archived = list(
                csv.DictReader(
                    io.StringIO((ROOT / "SLOW_RETRY.csv").read_text(encoding="utf8"))
                )
            )
            need(
                [{k: str(v) for k, v in r.items()} for r in rows] == archived
                and sum(gaps.values()) == 4097
            )
            pairs = list(islice(reader.replay(folder, source, paged=True), 32))
        else:
            need(not public["assessment"]["issues"])
            transcript = list(reader.replay(folder, source, paged=True))
            need(
                public["assessment"]
                == blind.run.assessment(
                    [r for r, _ in transcript],
                    {**public["events"], "final": "sealed"},
                    public["ms"],
                    public["code"],
                )
            )
            need([r["stage"] for r in records] == ["findings", "report"])
            n = int(records[0]["queries"])
            need(
                all(
                    int(r["queries"]) == int(r["success"]) == n
                    and int(r["covered_lines"]) == 25700
                    for r in records
                )
            )
            need(
                all(r["tool"] == "handoff" for r, _ in transcript[n:])
                and len(transcript) == n + 2
            )
            pairs = transcript[:n]
        result[label] = [
            (row, shown)
            for (row, _), (_, shown, _) in zip(
                pairs, prior._prefix(source, pairs), strict=True
            )
        ]
    need(set(result) == set("JMRY"))
    return source, result


def targets(logs):
    full = {(k, n) for k, t in logs.items() for n in range(1, len(t.splitlines()) + 1)}
    path = {x for x in full if x[0].startswith(("frontend-", "productcatalogservice-"))}
    services = {x for x in full if not x[0].startswith("loadgenerator-")}
    need(path < services < full)
    return {"path": path, "without_load": services, "all": full}


class Capacity:
    def __init__(self, source):
        self.source = source
        self.cost = {}
        self.position = {}
        self.cache = {}
        for key, text in source["logs"].items():
            for n, line in enumerate(text.splitlines(), 1):
                self.cost[key, n] = len(line.encode("utf8")) + 1
        for pod in sorted({key.split()[0] for key in source["logs"]}):
            coords = coverage._coordinates(source, ["logs", pod])
            self.position.update({c: i for i, c in enumerate(coords) if c is not None})
        need(self.position.keys() == self.cost.keys())

    def lower(self, missing):
        # Any legal filter returns at most one pod per call. A last LF can
        # be absent on every page, even with negative skip or exact take.
        by_pod = Counter()
        for coord in missing:
            by_pod[coord[0].split()[0]] += self.cost[coord]
        capacity = pages.LIMIT_BYTES + 1
        return sum((v + capacity - 1) // capacity for v in by_pod.values())

    def candidate(self, pod, start):
        if (pod, start) not in self.cache:
            args = {"command": "logs " + pod, "skip": start}
            ok, body, _ = pages.describe(self.source, args)
            need(ok)
            _, shown, _ = coverage._read(
                self.source, {"issued": 1, "arguments": args, "ok": ok}, body, None
            )
            need(shown)
            self.cache[pod, start] = (args, shown, h.digest(body))
        return self.cache[pod, start]

    def suffix(self, missing):
        by_pod = {}
        for c in missing:
            by_pod.setdefault(c[0].split()[0], set()).add(c)
        for pod in sorted(by_pod):
            remain = by_pod[pod]
            while remain:
                first = min(remain, key=self.position.__getitem__)
                args, shown, digest = self.candidate(pod, self.position[first])
                need(first in shown)
                remain.difference_update(shown)
                yield args, shown, digest

    def continue_reads(self, history, missing, steps):
        work = list(history)
        remaining = set(missing)
        now = work[-1]["ms"] if work else 0
        for args, shown, digest in steps:
            ok, text = reader.reply(self.source, work, "inspect", args, now, paged=True)
            need(ok and h.digest(text) == digest and remaining & shown)
            work.append(reader.receipt(work, "inspect", args, now, ok, text))
            remaining.difference_update(shown)
        need(not remaining and len(work) <= reader.LIMIT)

    def evaluate(self, history, missing):
        spare = reader.LIMIT - len(history)
        need(spare >= 0)
        low = self.lower(missing)
        steps = list(self.suffix(missing))
        high = len(steps)
        need(low <= high)
        if high <= spare:
            self.continue_reads(history, missing, steps)
            result = "attained"
        elif low > spare:
            result = "lost"
        else:
            result = "open"
        return [len(missing), spare, low, high, result]


def replay_change(source, history, take, replace=False):
    """Reissue the retained requests with new ordinals and identical replies."""
    bad = [v["issued"] for v in history if not v["ok"]]
    need(0 < take <= len(bad) and all(7 <= j <= 14 for j in bad))
    edits = set(bad[-take:])
    result = []
    for row in history:
        change = row["issued"] in edits
        if change and not replace:
            continue
        args = {"command": "pods"} if change else row["arguments"]
        ms = row["ms"]
        ok, body = reader.reply(source, result, "inspect", args, ms, paged=True)
        actual = reader.receipt(result, "inspect", args, ms, ok, body)
        if change:
            need(ok)
        else:
            need(actual == {**row, "issued": len(result) + 1})
        result.append(actual)
    return result


def restore(checker, history, missing):
    available = reader.LIMIT - len(history)
    definite = max(0, checker.lower(missing) - available)
    rejected = sum(not row["ok"] for row in history)
    attempted = {}
    if not rejected or not definite:
        return None
    for take in sorted({1, definite}):
        if take > rejected:
            continue
        edited = replay_change(checker.source, history, take)
        placebo = replay_change(checker.source, history, take, True)
        attempted[str(take)] = {
            "omit": checker.evaluate(edited, missing),
            "replace": checker.evaluate(placebo, missing),
        }
    return {"required_at_least": definite, "attempts": attempted}


def trace(checker, reads, target, contrast=False):
    hist = []
    missing = set(target)
    records = [checker.evaluate(hist, missing)]
    changes = {}
    for row, shown in reads:
        hist.append(row)
        need(len(hist) == row["issued"] and row["tool"] == "inspect")
        missing.difference_update(shown)
        entry = checker.evaluate(hist, missing)
        if (
            contrast
            and entry[-1] == "lost"
            and (records[-1][-1] != "lost" or len(hist) in (14, len(reads)))
        ):
            changes[str(len(hist))] = restore(checker, hist, missing)
        records.append(entry)
    last = max((i for i, r in enumerate(records) if r[-1] == "attained"), default=-1)
    first = next((i for i, r in enumerate(records) if r[-1] == "lost"), None)
    need(first is None or last < first)
    return {
        "prefixes": records,
        "last_feasible": last,
        "first_impossible": first,
        "edits": changes,
    }


def recover(root):
    source, traces = sources(root)
    checker = Capacity(source)
    groups = targets(source["logs"])
    need([len(v) for v in groups.values()] == [5641, 17735, 25700])
    return {
        label: {k: trace(checker, reads, v, label == "M") for k, v in groups.items()}
        for label, reads in traces.items()
    }


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return data
