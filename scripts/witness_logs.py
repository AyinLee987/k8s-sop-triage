"""R339. Look for direct linkage keys without persisting IDs, text or timestamps."""

import argparse
import json
import re
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import rpc_logs as logs
from scripts import status_archive

s, h, need = logs.s, logs.h, logs.need
DOC = s.DOC.with_name("WITNESS_LOGS.json")
DIGEST = "e1bb5bdd58a2384516a04a2e52f76fae752a45b8e02b582aa012f766071e2376"
PHRASE = "failed to send order confirmation"
NAME = r"(?:x-b3-)?(?:trace[._-]?parent|(?:trace|span)(?:[._-]?id)?)"
FIELD = re.compile(
    rf"""(?<![\w-])({NAME})["']?\s*[:=]\s*["']?([^\s"'\\,;}}\]]*)""", re.IGNORECASE
)
# Count unlabeled words separately. Do not treat a 16-hex span as a trace.
HEX = re.compile(r"\b(?:[0-9a-f]{32}|[0-9a-f]{16})\b", re.IGNORECASE)
PARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")
HEADER = re.compile(r"(?<![\w-])" + PARENT.pattern + r"(?![\w-])")
COUNTS = (
    "rows",
    "trace_field",
    "span_field",
    "parent_field",
    "hex16",
    "hex32",
    "valid_parent",
    "trace",
    "span",
    "pair",
    "unlabeled32",
    "phrase",
)
LAYERS = ("all", "after", "emitter_hits")


def valid(value, widths):
    return len(value) in widths and HEX.fullmatch(value) and int(value, 16) != 0


def single(values):
    return next(iter(values)) if len(values) == 1 else None


def identify(message, columns=()):
    """Return a set of counter names and ephemeral IDs for this log row only."""
    text = (message or "").replace('\\"', '"')
    flags = set()
    if PHRASE in text.lower():
        flags.add("phrase")
    traces, spans, loose = set(), set(), set()
    for m in HEX.finditer(text):
        word = m.group().lower()
        flags.add("hex" + str(len(word)))
        if (
            len(word) == 32
            and int(word, 16)
            and "-"
            not in (text[m.start() - 1 : m.start()], text[m.end() : m.end() + 1])
        ):
            loose.add(word)
    for match in HEADER.finditer(text):
        if all(int(v, 16) for v in match.groups()):
            flags.add("valid_parent")
            traces.add(match[1])
    fields = FIELD.findall(text)
    for key, value in fields + list(columns):
        name = re.sub("[._-]", "", key.lower().removeprefix("x-b3-"))
        if name == "traceparent":
            flags.add("parent_field")
            match = PARENT.fullmatch(value)
            if match and all(int(v, 16) for v in match.groups()):
                flags.add("valid_parent")
                traces.add(match[1])  # parent-id need not be the local span
        elif name.startswith("trace"):
            flags.add("trace_field")
            value = value.rsplit("/traces/", 1)[-1]
            if valid(value, (16, 32)):
                traces.add(value.lower())
        else:
            flags.add("span_field")
            if valid(value, (16,)):
                spans.add(value.lower())
    trace, span = single(traces), single(spans)
    if trace:
        flags.add("trace")
    if span:
        flags.add("span")
    if trace and span:
        flags.add("pair")
    bare = (
        single(loose)
        if not flags.intersection({"trace_field", "parent_field"})
        else None
    )
    if bare:
        flags.add("unlabeled32")
    return flags, (trace, span, bare)


def scan(db, split, emitter):
    """Full ledger, post window and the post-window emitter's word hits."""
    columns = [r[0] for r in db.execute("describe raw").fetchall()]
    direct = [k for k in columns if re.fullmatch(NAME, k, re.IGNORECASE)]
    fields = "".join(f', cast("{k}" as varchar)' for k in direct)
    query = f"""
        select "timestamp" >= ? and "timestamp" < ? as post,
               lower(container_name) = ? and regexp_matches(message, ?, 'i') as hit,
               case when regexp_matches(message, ?, 'i') then message end {fields}
          from raw"""
    cursor = db.execute(
        query,
        [
            split,
            split + 600,
            emitter.lower(),
            logs.PATTERN,
            "trace|span|[0-9a-f]{16}|" + PHRASE,
        ],
    )
    stats = {layer: dict.fromkeys(COUNTS, 0) for layer in LAYERS}
    pending = []
    while batch := cursor.fetchmany(4096):
        for after, hit, msg, *values in batch:
            groups = LAYERS[: 3 if after and hit else 2 if after else 1]
            for layer in groups:
                stats[layer]["rows"] += 1
            if msg is None and not direct:
                continue
            nonempty = [(k, v) for k, v in zip(direct, values, strict=True) if v]
            flags, ids = identify(msg, nonempty)
            for layer in groups:
                for flag in flags:
                    stats[layer][flag] += 1
            if after and hit and (ids[0] or ids[2]):
                pending.append(ids)
    return {"columns": columns, **stats}, pending


def compare(db, split, head, pending):
    """Compare within one ticket, exact operation, emitter and post window.

    Unique refers to one qualifying span per ID, not causal independence.
    One-to-one additionally requires a single candidate log for the key.
    """
    emitter, operation, _, after, _ = head
    errors = db.execute(
        """
        with spans as (
            select lower(cast(traceID as varchar)) as t, lower(cast(spanID as varchar)) as s,
                   serviceName, operationName, startTime, try_cast(statusCode as double) as code
            from raw
        ), dedup as (
            select *, count(*) over (partition by t,s) as copies from spans
        )
        select t,s,copies from dedup
         where serviceName=? and operationName=? and startTime>=? and startTime<?
           and isfinite(code) and code<>0 and code not between 200 and 399
        """,
        [emitter, operation, split * 10**6, (split + 600) * 10**6],
    ).fetchall()
    need(after[2] == 0 and len(errors) == after[1])
    spans = {
        (t, b)
        for t, b, n in errors
        if n == 1 and t and b and valid(t, (16, 32)) and valid(b, (16,))
    }
    traces = Counter(t for t, _, _ in errors)
    alone = {t for t, _ in spans if traces[t] == 1}
    log_ids = Counter(t for t, _, _ in pending if t)
    log_pairs = Counter((t, b) for t, b, _ in pending if t and b)
    return {
        "errors": len(errors),
        "trace_unique": sum(log_ids[t] for t in alone),
        "trace_one_to_one": sum(log_ids[t] == 1 for t in alone),
        "pair_unique": sum(log_pairs[key] for key in spans),
        "pair_one_to_one": sum(log_pairs[key] == 1 for key in spans),
        "unlabeled32_unique": sum(bare in alone for _, _, bare in pending if bare),
    }


class Reader(s.Reader):
    def __init__(self):
        self.deadline = time.monotonic() + 1800
        self.remaining = 750 * 2**20
        index = json.loads(
            self.get(
                f"api/datasets/phamquiluan/RCAEval/revision/{s.REV}?blobs=true",
                8 * 2**20,
            )
        )
        self.files = logs.inventory(index) | s.inventory(index)


def check(entry, ref, emitter):
    need(set(entry) == {"columns", *LAYERS, "matches"})
    need({"timestamp", "message", "container_name"} <= set(entry["columns"]))
    need(all(re.fullmatch(r"[A-Za-z_][\w.-]*", k) for k in entry["columns"]))
    expected = [
        ref["n"],
        sum(v[1][0] for v in [ref["unmapped"], *ref["services"].values()]),
        ref["services"][emitter][1][1],
    ]
    for layer, n in zip(LAYERS, expected, strict=True):
        tally = entry[layer]
        need(set(tally) == set(COUNTS) and tally["rows"] == n)
        need(all(type(v) is int and 0 <= v <= n for v in tally.values()))
    for field in COUNTS:
        need(
            entry["emitter_hits"][field] <= entry["after"][field] <= entry["all"][field]
        )
    hits, matches = entry["emitter_hits"], entry["matches"]
    if not (hits["trace"] or hits["unlabeled32"]):
        need(matches is None)
        return
    need(
        set(matches)
        == {
            "errors",
            "trace_unique",
            "trace_one_to_one",
            "pair_unique",
            "pair_one_to_one",
            "unlabeled32_unique",
        }
    )
    need(all(type(v) is int and v >= 0 for v in matches.values()))
    need(matches["unlabeled32_unique"] <= hits["unlabeled32"])
    for key in ("trace", "pair"):
        need(matches[key + "_one_to_one"] <= matches[key + "_unique"] <= hits[key])


def build():
    import duckdb

    need(duckdb.__version__ == "1.4.3")
    refs = logs.verified()
    charts = status_archive.verified()
    reader = Reader()
    results = {}
    with TemporaryDirectory(prefix="witness-") as tmp:
        file = Path(tmp) / "sample.parquet"
        file.write_bytes(reader.parquet("cases.parquet"))
        with duckdb.connect() as db:
            ordered = s.order(db, file)
        file.unlink()
        for q, (name, split, n) in ordered.items():
            head = charts[q]["tools"]["A"][0]
            file.write_bytes(reader.parquet(name + "/logs.parquet"))
            with duckdb.connect(
                config={"threads": 2, "max_temp_directory_size": "0B"}
            ) as db:
                db.read_parquet(str(file)).create_view("raw")
                entry, pending = scan(db, split, head[0])
            file.unlink()
            entry["matches"] = None
            if pending:
                file.write_bytes(reader.parquet(name + "/traces.parquet"))
                with duckdb.connect(
                    config={"threads": 2, "max_temp_directory_size": "0B"}
                ) as db:
                    db.read_parquet(str(file)).create_view("raw")
                    need(db.execute("select count(*) from raw").fetchone()[0] == n)
                    entry["matches"] = compare(db, split, head, pending)
                file.unlink()
            check(entry, refs[q], head[0])
            results[q] = entry
            if len(results) % 5 == 0:
                print(q, "checked", flush=True)
            time.sleep(0.4)
    return {
        "logs": logs.DIGEST,
        "traces": status_archive.DIGEST,
        "observations": results,
    }


def verified():
    data = h.get(DOC)
    need(
        h.digest(data) == DIGEST
        and data["logs"] == logs.DIGEST
        and data["traces"] == status_archive.DIGEST
    )
    refs, charts = logs.verified(), status_archive.verified()
    rows = data["observations"]
    need(rows.keys() == refs.keys() == charts.keys())
    for q, entry in rows.items():
        check(entry, refs[q], charts[q]["tools"]["A"][0][0])
    return rows


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--rebuild", action="store_true")
    if cli.parse_args().rebuild:
        need(h.digest(build()) == DIGEST)
    rows = verified()
    for layer in LAYERS:
        print(layer, {k: sum(r[layer][k] for r in rows.values()) for k in COUNTS})
    print(
        "tickets requiring trace lookup",
        sum(r["matches"] is not None for r in rows.values()),
    )
