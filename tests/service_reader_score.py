"""Frozen evidence and citation criteria for the three synthetic Service sheets."""

from __future__ import annotations

import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

import service_reader_pack as task

from triage import holmes_io

_MANIFEST = {
    "books": {
        "A": "8a263ceb392b9e73ee353a18b0e637924ead4c6aac70eeb767ec8293d077369d",
        "B": "4c9ea54a8c6f1622ef6e674c55f7a2a641d9d86707e5bf0311d0662251629a72",
        "C": "32c34194646ca487d4af4970c219dd81d13e5808b9f3ee4f7881ce826fc4468d",
    },
    "reference_sha256": "c803f1172a4dcaa2eaf294ff7701c98292055a808c63b70eae8b1c3793a30dcc",
    "scenarios": 36,
    "version": 1,
}
_require = task._require
_DECISIONS = "STMD"


def _grade(item, response):
    visible, _ = item["key"]
    full = item["full"]
    _require(visible in task._MODES.values() and full in task._MODES.values())
    valid = (
        type(response) is list
        and len(response) == 2
        and response[0] in task._MODES.values()
        and type(response[1]) is list
        and all(type(n) is int and n > 0 for n in response[1])
    )
    code = response[0] if valid else None
    exact = valid and holmes_io._same_json(response, item["key"])
    decisive = code in tuple(_DECISIONS)
    return Counter(
        cases=1,
        valid=int(valid),
        classification=int(code == visible),
        exact=int(exact),
        reference_visible=int(visible == full),
        full_supported=int(exact and full == visible),
        supported_decisions=int(exact and decisive),
        unsupported_decisions=int(decisive and code != visible),
        bad_citations=int(code == visible and not exact),
        uncertain=int(code == "U"),
        conflicts=int(exact and code == "X"),
        partial=int(exact and code == "P"),
        ready_unknown=int(exact and code == "R"),
    )


def _check(sheets, keys):
    _require(task.manifest(sheets, keys) == _MANIFEST)
    _require(set(sheets) == set(keys) == set(task._BOOKS))
    for index in range(_MANIFEST["scenarios"]):
        versions = [row for block in keys.values() for row in block.values() if row["case"] == index]
        _require(len(versions) == 3 and {v["arm"] for v in versions} == set(task._ARMS))
        _require(len({v["full"] for v in versions}) == 1)


def collect(replies):
    sheets, keys = task.build()
    _check(sheets, keys)
    _require(type(replies) is dict and replies.keys() == sheets.keys())
    totals = {arm: Counter() for arm in task._ARMS}
    by_book = {}
    for book, items in keys.items():
        answers = replies[book]
        _require(type(answers) is dict and not answers.keys() - items.keys())
        rows = sheets[book].splitlines()[-len(items) :]
        by_book[book] = {}
        for (page, item), line in zip(items.items(), rows, strict=True):
            _require(json.loads(line)["id"] == page)
            arm = item["arm"]
            score = _grade(item, answers.get(page))
            score["page_bytes"] = len(line.encode())
            totals[arm].update(score)
            by_book[book].setdefault(arm, Counter()).update(score)
    canonical = json.dumps(replies, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return {
        "version": 1,
        "synthetic": True,
        "response_sha256": sha256(canonical.encode()).hexdigest(),
        "manifest": _MANIFEST,
        "totals": totals,
        "by_book": by_book,
    }


if __name__ == "__main__":
    try:
        report = collect(holmes_io.parse_object(sys.stdin.buffer.read().decode()))
    except Exception:  # noqa: BLE001 - do not print raw replies on input errors
        raise SystemExit("Could not check the frozen synthetic sheets.") from None
    print(json.dumps(report, sort_keys=True))
