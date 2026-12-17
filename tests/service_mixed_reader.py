"""A second predeclared crossover on new services with two count presentations."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

import service_reader_pack as original
import service_reader_score as rubric

from triage import decision_correction, holmes_io, service_recovery

_require = original._require
_NAMES = ("frontend", "emailservice", "paymentservice", "adservice", "productcatalogservice", "shippingservice")
_MODES = {"mixed": "X", "mixed_gap": "X", "match": "M", "differ": "D", "partial": "P", "timeout": "U"}
_VIEWS = ("first", "revised")
_BOOKS = ("L", "Q")
_MANIFEST = {
    "books": {
        "L": "7a3eff4532be54e9d08acf8e248cb770ba0cee10a751819242e3bc88cdb0f1ec",
        "Q": "2c67cdd0147395811d6b2cb8ca80d4e5c77cb557d7801c0da1737ce1d162da32",
    },
    "reference_sha256": "19e3a28f8e8a00302ec47deb3a7fb381623a9e068d55a3eab0b6ca8fd51e31ca",
    "scenarios": 36,
    "version": 2,
}


def _fixture(name, mode, rng):
    first = "slice_port" if mode == "differ" else "aligned"
    variant = {
        "mixed": "mixed",
        "mixed_gap": "mixed",
        "match": "both_match",
        "differ": "both_differ",
        "partial": "name",
        "timeout": "mixed",
    }[mode]
    fixture = original.cases._fixture(name, variant, first, rng.choice((False, True)))
    if mode == "mixed_gap":
        rows = fixture["endpointslices"][0]
        row = deepcopy(rows[0])
        row["metadata"]["name"] += "-third"
        row["endpoints"][0]["addresses"] = ["192.0.2.3"]
        row["ports"] = []
        rows.insert(rng.randrange(3), row)
    return fixture


def _page(name, mode, index, revised):
    rng = random.Random(610037 + index)
    fixture = _fixture(name, mode, rng)
    history = original.cases._history(name, fixture, rng.choice((False, True)))
    if mode == "timeout":
        original.receipts._alter(history, "error_alone")
    bodies = original._visible(history)
    selected = {"turn": 2, "issued": 3, "kind": "address_field", "receipt": "awaiting"}
    receipt, _ = decision_correction._receipt(history, selected)
    note = service_recovery._check(history, selected, receipt, include_mixed=revised)
    first = rng.randrange(2, 92)
    service, error = rng.sample([first, first + 1], 2)
    retry = first + 2
    rows = [
        {"n": service, "svc": bodies[1]},
        {"n": error, "slices": bodies[2]},
        {"n": retry, "slices": {"receipt": receipt, "ready_ports": note.get("ready_ports")}},
    ]
    rng.shuffle(rows)
    title, port, target = original.lab.control._PORTS[name]
    row = {"ref": [name, title, "TCP", port, target], "calls": rows}
    full = _MODES[mode]
    visible = "U" if full == "X" and not revised else full
    return row, {
        "case": index,
        "arm": _VIEWS[int(revised)],
        "full": full,
        "key": [visible, [] if visible == "U" else [service, retry]],
    }


def build():
    _require(not set(_NAMES).intersection(original._NAMES))
    worlds = [(n, m, i, j) for i, n in enumerate(_NAMES) for j, m in enumerate(_MODES)]
    books, keys = {}, {}
    for b, book in enumerate(_BOOKS):
        order = list(enumerate(worlds))
        random.Random(21937 + b).shuffle(order)
        lines = [original._RULES, ""]
        keys[book] = {}
        for number, (index, (name, mode, i, j)) in enumerate(order, 1):
            page, key = _page(name, mode, index, bool((i + j + b) % 2))
            code = book + str(number).zfill(2)
            lines.append(original._dump({"id": code, **page}))
            keys[book][code] = key
        books[book] = "\n".join(lines) + "\n"
    return books, keys


def manifest(books, keys):
    info = original.manifest(books, keys)
    return {**info, "version": 2, "scenarios": len(_NAMES) * len(_MODES)}


def collect(replies):
    books, keys = build()
    _require(manifest(books, keys) == _MANIFEST)
    _require(type(replies) is dict and replies.keys() == books.keys())
    totals = {arm: Counter() for arm in _VIEWS}
    by_reader = {}
    for book, pages in keys.items():
        answers = replies[book]
        _require(type(answers) is dict and not answers.keys() - pages.keys())
        by_reader[book] = {}
        for (code, item), line in zip(pages.items(), books[book].splitlines()[-len(pages) :], strict=True):
            _require(json.loads(line)["id"] == code)
            score = rubric._grade(item, answers.get(code))
            score["page_bytes"] = len(line.encode())
            arm = item["arm"]
            by_reader[book].setdefault(arm, Counter()).update(score)
            totals[arm].update(score)
    canonical = json.dumps(replies, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return {
        "manifest": manifest(books, keys),
        "response_sha256": sha256(canonical.encode()).hexdigest(),
        "synthetic": True,
        "totals": totals,
        "by_book": by_reader,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--out", type=Path)
    options.add_argument("--score", action="store_true")
    args = parser.parse_args(argv)
    if args.score:
        try:
            report = collect(holmes_io.parse_object(sys.stdin.buffer.read().decode()))
        except Exception:  # noqa: BLE001 - answer content stays local
            parser.error("Cannot verify reader replies.")
    else:
        sheets, keys = build()
        if args.out:
            args.out.mkdir(exist_ok=False)
            for k, s in sheets.items():
                with (args.out / (k + ".txt")).open("x", encoding="utf8", newline="\n") as f:
                    f.write(s)
        report = manifest(sheets, keys)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
