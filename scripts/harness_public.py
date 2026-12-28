"""Rebuild the non-text decision ledger for the first three shadow studies.

All CLI data are checked offline before extracting a finite set of public codes.
A multi-item review is one row. Never export raw answers, ticket IDs or timestamps.
"""

from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.harness_audit import audit_fixed
from scripts.harness_probe import DEV, cost, path_key
from scripts.harness_session import get
from scripts.secondary_audit import BINDINGS, audited

FIELDS = (
    "phase",
    "report",
    "author",
    "arm",
    "rep",
    "read1",
    "read2",
    "move_to_note",
    "expected",
    "invalid_items",
    "exact",
    "support",
    "tokens",
    "cached",
    "output",
    "seconds",
)


def joined(values):
    return "+".join(map(str, sorted(values))) or "none"


def rows(lab, root):
    audit_fixed(root)
    checked = audited(lab, root)
    for arm in ("base", "general", "domain", "composed"):
        for rep in (1, 2):
            session = get(root / "train" / f"{arm}{rep}" / "session.json")
            ids, move = path_key(session)
            yield single("learn", DEV, arm, rep, ids, move, cost(session))
    for r in get(root / "actions.json"):
        yield single(
            "transfer", r["case"], r["arm"], r["rep"], r["reads"], r["move"], r
        )
    verdict = get(root / "fixed" / "support.json")
    for r in get(root / "fixed" / "actions.json"):
        yield single(
            "fixed",
            r["case"],
            r["arm"],
            r["rep"],
            r["pair"],
            r["move"],
            r,
            verdict[str(r["slot"])],
        )
    actions = get(root / "secondary" / "actions.json")
    for slot in range(56):
        group = [v for v in actions if v["slot"] == slot]
        r = group[0]
        case, author = r["case"], r["author"]
        moved = joined(v["item"] for v in group if v["move"] is True)
        invalid = joined(v["item"] for v in group if v["move"] is None)
        expected = joined(
            i
            for (c, a, i), (_, _, extra) in BINDINGS.items()
            if (c, a) == (case, author) and extra
        )
        yield {
            "phase": "handoff",
            "report": case,
            "author": author,
            "arm": r["arm"],
            "rep": r["rep"],
            "move_to_note": moved,
            "expected": expected,
            "invalid_items": invalid,
            "exact": int(moved == expected and invalid == "none"),
            **usage(r),
        }
    if sum(checked[k]["tokens"] for k in checked) != sum(
        r["tokens"] for r in {x["slot"]: x for x in actions}.values()
    ):
        raise ValueError("cost reconciliation failed")


def usage(r):
    return {k: r[k] for k in ("tokens", "cached", "output", "seconds")}


def single(phase, case, arm, rep, ids, move, r, support=""):
    expected = 0 if case == "FL10-r1" else 2
    return {
        "phase": phase,
        "report": case,
        "author": "holmes",
        "arm": arm,
        "rep": rep,
        "read1": ids[0],
        "read2": ids[1] if len(ids) == 2 else "",
        "move_to_note": "missing" if move is None else (move or "none"),
        "expected": expected or "none",
        "invalid_items": "quote" if move is None else "none",
        "exact": int(move == expected),
        "support": support,
        **usage(r),
    }


def export(lab, root):
    records = sorted(
        rows(lab, root), key=lambda r: tuple(str(r.get(k, "")) for k in FIELDS[:7])
    )
    if len(records) != 100:
        raise ValueError("expected all 100 executor decisions")
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    return buffer.getvalue()


if __name__ == "__main__":
    text = export(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
    sys.stdout.write(text)
