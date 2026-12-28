"""Read the four archived Codex pilot pairs without loading any judge packets.

The shuffled panel key does not identify the model. Match each seat against
the unique public measurements in docs/CODEX_LIVE_PAIR.md and freeze the
matching receipt. Ticket hashes are retrospective, not submission-time seals.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

from scripts.fv_handoff import check
from scripts.secondary_review import BLIND, read_ticket
from triage.holmes_io import diagnosis_block

# In original panel order: case, observed seconds, user requests, reconstructed
# UTF-8 ticket digest, panel key digest (normalized to LF).
_PANELS = (
    (
        "FL05",
        165,
        467,
        "b329c41f4d233a7fa077cf05c5cc0e1bf71071ee6b08b641129008de52f9d372",
        "34a3c981d203c454ccc33c95348d21a8063b428bd2eeb3bb002109cfd988e84f",
    ),
    (
        "FL09",
        166,
        331,
        "25ddfc2e67a5ee1b80ce67453d8204bcdc63560545bfb88160f76a4d60bccf24",
        "4fe7e81841b7b8abee1bbe60d51dbbeb3c2c9374e70f9dfbfddfe2280c60957c",
    ),
    (
        "FL04",
        166,
        362,
        "460b61d3ae85068deb6fa286ba3e4ef0d8635d13b56c0878fa319682e3ef2577",
        "6795cb0bfd068f6f7bd42908b763c81de572169d4c6ef4dbb864bb6c40accd40",
    ),
    (
        "FL01",
        166,
        451,
        "9e85e011cb159958cf26e85332e4de731594c6a52524c002706fb8859075d2d1",
        "ca550f8bf15378a855cb15b6667ddac73b5f3f1c92657ea724f0da28b7b2c4f5",
    ),
)

# Queries, logs, repeated operations (including failures), failures, elapsed
# seconds, root count, SHA-256 of the submitted bytes.
_REPORTS = {
    ("FL05", "sol"): (
        30,
        23,
        9,
        0,
        242.2,
        1,
        "eeb41991729e9eb7bf61cc0e1c9db6eb1a5ecdeac5d687767cd6865aa5e8eb30",
    ),
    ("FL05", "astra"): (
        24,
        17,
        0,
        0,
        362.0,
        1,
        "06a3e001895bda715ce5b329f592bb0ee2cb71e55a72123f444e3845ec027698",
    ),
    ("FL09", "sol"): (
        30,
        23,
        3,
        3,
        456.8,
        2,
        "57589a53b59806f7d5de919582e10723b38bcd3045b533050c22482ac5783197",
    ),
    ("FL09", "astra"): (
        23,
        17,
        0,
        0,
        363.6,
        1,
        "06e63a2d6fc2b5ecf73939320e9154a3ecc526598a9b8a1ff54d2857e0582084",
    ),
    ("FL04", "sol"): (
        30,
        26,
        9,
        1,
        421.9,
        2,
        "fa2df689a5838e0b7dfd13023f18147af0bcec252b1819ad1d62cd1e497e3b53",
    ),
    ("FL04", "astra"): (
        25,
        19,
        2,
        0,
        579.1,
        2,
        "50a2453d0805d4ab2d54a5040802cfeffa972136b0a60f0546c5fc2f568defc1",
    ),
    ("FL01", "sol"): (
        30,
        23,
        4,
        3,
        402.9,
        2,
        "fa831139d077d4485f6f8b0c701d6a7a2bd22a2eb949d7742ecb16cd9050729e",
    ),
    ("FL01", "astra"): (
        28,
        21,
        5,
        0,
        477.8,
        1,
        "59ca5bd2177e26c4a4a83ddbacb0445e1d39cf0e571b3edb187ffbe227bda6ea",
    ),
}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _counts(calls, elapsed):
    """The panel counted distinct successful ops. Public repeats count all ops."""
    ops = []
    successes = set()
    failures = 0
    previous = 0
    for n, call in enumerate(calls, 1):
        op, at = call["op"], call["at"]
        _require(
            type(call["n"]) is int
            and call["n"] == n
            and isinstance(op, str)
            and op
            and type(at) in (int, float)
            and previous <= at <= elapsed,
            "invalid pilot query sequence",
        )
        previous = at
        ops.append(op)
        if "digest" in call:
            _require(
                re.fullmatch("[a-f0-9]{64}", call["digest"]), "invalid query digest"
            )
            successes.add(op)
        else:
            failures += 1
    stats = {
        "queries": len(ops),
        "logs": sum(op.startswith("logs ") for op in ops),
        "errors": failures,
        "unique": len(successes),
        "elapsed": round(elapsed, 1),
    }
    return stats, len(ops) - len(set(ops))


def _ticket(scene, span, requests, expected):
    ticket = read_ticket(scene)
    _require(_digest(ticket.encode()) == expected, "ticket checksum mismatch")
    match = re.search(r"(\d+)\s*秒[^\d\n]{0,60}(\d+)\s*个", ticket)
    _require(
        match and tuple(map(int, match.groups())) == (span, requests),
        "pilot window or request count mismatch",
    )
    return check(ticket)


def _paper(folder, entry, case, ticket, private_ids):
    opened = float((folder / "opened").read_text())
    elapsed = float((folder / "end").read_text()) - opened
    _require(math.isfinite(opened) and 0 < elapsed <= 720, "invalid pilot timing")
    paths = sorted(folder.glob("[0-9][0-9].json"))
    _require(
        [p.name for p in paths] == [f"{n:02d}.json" for n in range(1, len(paths) + 1)],
        "incomplete pilot sequence",
    )
    stats, repeats = _counts([json.loads(p.read_bytes()) for p in paths], elapsed)
    _require(
        all(entry[k] == v for k, v in stats.items()), "panel measurements diverged"
    )
    raw = (folder / "answer.md").read_bytes()
    receipt = (folder / "receipt").read_text().strip()
    _require(_digest(raw) == receipt, "invalid submission receipt")
    text = raw.decode("utf-8-sig")
    for identifier in private_ids:
        text = text.replace(identifier, "[匿名]")
        _require(identifier not in ticket, "private identifier in pilot ticket")
    text = check(BLIND.sub("[匿名]", text))
    report, status = diagnosis_block(text)
    _require(status == "complete", "incomplete pilot decision")
    roots = report["root_causes"]
    roles = [r["role"] for r in roots]
    _require(roles in (["primary"], ["primary", "secondary"]), "unexpected root roles")
    measurements = (
        stats["queries"],
        stats["logs"],
        repeats,
        stats["errors"],
        stats["elapsed"],
        len(roots),
        receipt,
    )
    matches = [
        who
        for (c, who), expected in _REPORTS.items()
        if c == case and expected == measurements
    ]
    _require(len(matches) == 1, "no unique public pilot match")
    secondary = {"2": roots[1]} if len(roots) == 2 else {}
    return (
        matches[0],
        {"ticket": ticket, "report": text, "secondary": secondary},
        opened,
    )


def inputs(lab: Path) -> dict:
    """Return eight private, anonymized reports. Reads only the four pilot pairs."""
    papers = {}
    used = set()
    for index, (case, span, count, ticket_hash, key_hash) in enumerate(_PANELS, 1):
        raw = (lab / f"panel{index}.key").read_bytes()
        _require(_digest(raw.replace(b"\r\n", b"\n")) == key_hash, "changed pilot key")
        panel = json.loads(raw)
        _require(set(panel) == {case}, "unexpected pilot panel")
        entries = panel[case]["pair"]
        seats = {e["seat"] for e in entries}
        _require(
            len(entries) == len(seats) == 2
            and not used.intersection(seats)
            and all(re.fullmatch("[a-z0-9]{6}", s) for s in seats),
            "bad seat mapping",
        )
        used.update(seats)
        folders = [lab / "seats" / e["seat"] for e in entries]
        scopes = [json.loads((d / "scope.json").read_bytes()) for d in folders]
        slot = scopes[0]["slot"]
        _require(
            scopes[0] == scopes[1] and re.fullmatch("[a-z]+", slot),
            "mismatched scene assignment",
        )
        ticket = _ticket(lab / slot, span, count, ticket_hash)
        starts = []
        for folder, entry in zip(folders, entries, strict=True):
            author, paper, start = _paper(folder, entry, case, ticket, seats | {slot})
            _require((case, author) not in papers, "duplicate pilot identity")
            papers[case, author] = paper
            starts.append(start)
        _require(
            round(abs(starts[0] - starts[1]), 1) == panel[case]["start_diff"],
            "mismatched pilot starts",
        )
    _require(
        set(papers) == set(_REPORTS)
        and sum(bool(p["secondary"]) for p in papers.values()) == 4,
        "incomplete pilot",
    )
    return papers
