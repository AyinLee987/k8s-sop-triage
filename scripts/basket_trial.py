"""Offline basket investigation. Only prepare and score use the private key.

The operator must reserve arena/.executor for the trusted runner. Local files
and hashes do not isolate a participant who can edit both sides of the log.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.receipt_trial import _bytes, _digest, _read, _room, _write

LIMIT = 3
OPS = ("http", "before", "write", "order", "charge")
VERSION = 2
EXECUTOR = ".executor"


def _append(path, value):
    """Claim a new name exclusively. Leave an interrupted write visible to replay."""
    data = _bytes(value)
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if os.name == "posix":
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def _journal(path):
    saved = _read(path)
    # An interrupted final byte can still leave a parseable JSON document.
    if path.stat().st_size != len(_bytes(saved)):
        raise ValueError("incomplete journal record")
    return saved


def _directory(path):
    if (
        path.is_symlink()
        or getattr(path, "is_junction", lambda: False)()
        or not path.is_dir()
    ):
        raise ValueError("missing or linked trial directory")
    return path


def _manifest(arena, digest):
    saved = _journal(_directory(arena / EXECUTOR) / "trial.json")
    if (
        set(saved) != {"version", "suite", "key_digest"}
        or type(saved["version"]) is not int
        or saved["version"] != VERSION
        or saved.get("suite") != digest
        or not isinstance(saved.get("key_digest"), str)
    ):
        raise ValueError("missing or mismatched executor state")
    return saved


def _head(reader, suite, index, digest):
    return {
        "version": VERSION,
        "reader": reader,
        "suite": suite,
        "step": index,
        "digest": digest,
    }


def _validate(tasks, pages):
    if (
        not isinstance(tasks, dict)
        or not isinstance(pages, dict)
        or not 1 <= len(tasks) <= 99
    ):
        raise ValueError("invalid task set")
    tickets = {f"T{n:02d}" for n in range(1, len(tasks) + 1)}
    if set(tasks) != tickets or set(pages) != tickets:
        raise ValueError("mismatched task numbers")
    for ticket, task in tasks.items():
        if not isinstance(task, dict) or set(task) != {"client", "sources"}:
            raise ValueError("invalid task")
        sources = task["sources"]
        if (
            not isinstance(sources, list)
            or not sources
            or any(op not in OPS for op in sources)
            or len(set(sources)) != len(sources)
            or not isinstance(pages[ticket], dict)
            or not set(sources) <= pages[ticket].keys()
        ):
            raise ValueError("invalid sources")


def prepare(capture, out, seed=None):
    from experiments.business.basket_cases import PROMPT, compose

    if out.exists() or out.is_symlink():
        raise FileExistsError("expected a new trial directory")
    seed = secrets.randbits(128) if seed is None else seed
    tasks, pages, key = compose(_read(capture), seed)
    _validate(tasks, pages)
    brief = {"prompt": PROMPT, "tasks": tasks, "limit": LIMIT}
    out.mkdir(parents=True, exist_ok=False)
    arena, local = out / "arena", out / "local"
    arena.mkdir()
    local.mkdir(mode=0o700)
    executor = arena / EXECUTOR
    executor.mkdir(mode=0o700)
    _write(arena / "brief.json", brief)
    _write(arena / "pages.json", pages)
    digest = _digest([brief, pages])
    private = {"key": key, "seed": seed, "suite": digest}
    seal = _digest(private)
    _append(local / "key.json", {**private, "digest": seal})
    _append(
        executor / "trial.json",
        {"version": VERSION, "suite": digest, "key_digest": seal},
    )


def _dataset(arena):
    brief = _read(arena / "brief.json")
    pages = _read(arena / "pages.json")
    if (
        set(brief) != {"prompt", "tasks", "limit"}
        or not isinstance(brief["prompt"], str)
        or type(brief["limit"]) is not int
        or brief["limit"] != LIMIT
    ):
        raise ValueError("invalid brief")
    _validate(brief["tasks"], pages)
    return brief, pages, _digest([brief, pages])


def begin(arena, reader):
    room = _room(arena, reader)
    brief, _, digest = _dataset(arena)
    _manifest(arena, digest)
    if room.exists():
        raise FileExistsError("reader already started")
    ledger = arena / EXECUTOR / reader
    ledger.mkdir(mode=0o700, exist_ok=False)
    start = {"version": VERSION, "suite": digest, "reader": reader}
    _append(ledger / "head-000.json", _head(reader, digest, 0, _digest(start)))
    room.mkdir(exist_ok=False)
    _append(room / "begin.json", start)
    return brief


def _step(tasks, pages, history, requests):
    if not requests or not requests.keys() <= tasks.keys():
        raise ValueError("unknown or missing ticket")
    results = {}
    for ticket, op in requests.items():
        if op not in OPS or op not in tasks[ticket]["sources"]:
            raise ValueError("operation not available for this ticket")
        if len(history[ticket]) >= LIMIT:
            raise ValueError("query budget exhausted")
        results[ticket] = {"op": op, "reply": pages[ticket][op]}
    for ticket, result in results.items():
        history[ticket].append(result)
    return results


def _entry(reader, digest, index, previous, results):
    data = {
        "reader": reader,
        "suite": digest,
        "step": index,
        "previous": previous,
        "results": results,
    }
    return {**data, "digest": _digest(data)}


def _resume(arena, reader):
    """Replay each step from its operation names, including per-ticket budgets."""
    room = _directory(_room(arena, reader))
    brief, pages, digest = _dataset(arena)
    _manifest(arena, digest)
    ledger = _directory(arena / EXECUTOR / reader)
    start = _journal(room / "begin.json")
    if _bytes(start) != _bytes({"version": VERSION, "suite": digest, "reader": reader}):
        raise ValueError("session mismatch")
    tasks = brief["tasks"]
    history = {ticket: [] for ticket in tasks}
    previous = _digest(start)
    # Read the executor's immutable high-water marks first. A missing tail,
    # missing receipt or partial write must never become a cheaper history.
    heads = {p.name for p in ledger.iterdir()}
    n = len(heads) - 1
    if not 0 <= n <= len(tasks) * LIMIT or heads != {
        f"head-{i:03d}.json" for i in range(n + 1)
    }:
        raise ValueError("invalid executor history")
    if _bytes(_journal(ledger / "head-000.json")) != _bytes(
        _head(reader, digest, 0, previous)
    ):
        raise ValueError("invalid initial high-water mark")
    names = {file.name for file in room.iterdir()} - {"begin.json"}
    if len(names) != n:
        raise ValueError("incomplete or truncated transcript")
    for index in range(1, n + 1):
        name = f"step-{index:03d}.json"
        if name not in names:
            raise ValueError("unexpected step file")
        saved = _journal(room / name)
        rows = saved.get("results")
        if not isinstance(rows, dict) or any(
            not isinstance(row, dict) for row in rows.values()
        ):
            raise ValueError("invalid transcript")
        requests = {ticket: row.get("op") for ticket, row in rows.items()}
        results = _step(tasks, pages, history, requests)
        entry = _entry(reader, digest, index, previous, results)
        if _bytes(saved) != _bytes(entry):
            raise ValueError("transcript mismatch")
        previous = entry["digest"]
        head = _journal(ledger / f"head-{index:03d}.json")
        if _bytes(head) != _bytes(_head(reader, digest, index, previous)):
            raise ValueError("executor transcript mismatch")
    return room, tasks, pages, digest, previous, history, n


def ask(arena, reader, arguments):
    room, tasks, pages, digest, previous, history, n = _resume(arena, reader)
    if len(arguments) == 1 and arguments[0] in OPS:
        requests = dict.fromkeys(tasks, arguments[0])
    else:
        requests = {}
        for arg in arguments:
            ticket, sep, op = arg.partition("=")
            if not sep or ticket in requests:
                raise ValueError(
                    "use a single operation or one T01=http assignment per ticket"
                )
            requests[ticket] = op
    results = _step(tasks, pages, history, requests)
    entry = _entry(reader, digest, n + 1, previous, results)
    # Competing writers for the same replayed prefix must claim the same
    # filename. Only the winner may log a reply, and no reply precedes both writes.
    ledger = arena / EXECUTOR / reader
    _append(
        ledger / f"head-{n + 1:03d}.json", _head(reader, digest, n + 1, entry["digest"])
    )
    _append(room / f"step-{n + 1:03d}.json", entry)
    return {ticket: result["reply"] for ticket, result in results.items()}


def _private(root, digest):
    secret = _journal(_directory(root / "local") / "key.json")
    seal = secret.pop("digest", None)
    if (
        set(secret) != {"suite", "seed", "key"}
        or secret["suite"] != digest
        or type(secret["seed"]) is not int
        or _digest(secret) != seal
        or _manifest(root / "arena", digest)["key_digest"] != seal
    ):
        raise ValueError("unexpected trial key")
    return secret


def score(root, reader, answers, out):
    from triage.basket_review import compare

    _, tasks, pages, digest, previous, history, _ = _resume(root / "arena", reader)
    if not isinstance(answers, dict) or answers.keys() != tasks.keys():
        raise ValueError("one answer per ticket required")
    records = compare(tasks, pages, history, answers)
    # No key, seed, or grading routine is needed to construct the review.
    secret = _private(root, digest)
    from experiments.business.basket_score import summarize

    summary, details = summarize(records, secret["key"])
    out.mkdir(parents=True, exist_ok=False)
    _write(
        out / "review.json",
        {"suite": digest, "reader": reader, "transcript": previous, "records": records},
    )
    _write(out / "summary.json", summary)
    _write(out / "measures.json", details)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("prepare")
    build.add_argument("--capture", required=True, type=Path)
    build.add_argument("--out", required=True, type=Path)
    build.add_argument("--seed", type=int)
    for name in ("begin", "ask", "score"):
        command = commands.add_parser(name)
        command.add_argument("--reader", required=True)
        if name == "score":
            for option in ("root", "answers", "out"):
                command.add_argument("--" + option, type=Path, required=True)
        else:
            command.add_argument("--arena", type=Path, required=True)
        if name == "ask":
            command.add_argument(
                "queries",
                nargs="+",
                help="one operation for every ticket, or T01=http T02=write",
            )
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            prepare(args.capture, args.out, args.seed)
            return
        if args.action == "begin":
            result = begin(args.arena, args.reader)
        elif args.action == "ask":
            result = ask(args.arena, args.reader, args.queries)
        else:
            result = score(args.root, args.reader, _read(args.answers), args.out)
    except (ValueError, OSError, ArithmeticError, RecursionError):
        parser.error(
            "invalid input, damaged trial, unavailable query, or output already exists"
        )
    print(
        json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
