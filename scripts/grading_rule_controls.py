"""Check V4 verdict validation on exhaustive synthetic rows, without opening any grade packets."""

import argparse
import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import compare_grades

BOOL = (False, True)
CELLS = (*product(("对", "没定"), ("对", "如实未定", "没定", "错")), ("错", "-"))
CLAIMS = tuple(product(("通过", "部分", "错"), BOOL, BOOL))


def _oracle(cells, decidable, extra):
    """Count the two ways a correctly located cause can earn credit under the V4 rubric."""
    located = sum(location == "对" for location, _ in cells)
    definite = cells.count(("对", "对"))
    allowed_unknown = sum(
        cell == ("对", "如实未定") and not required
        for cell, required in zip(cells, decidable, strict=True)
    )
    if not located:
        return "错", False, False
    if extra or definite + allowed_unknown < len(cells):
        return "部分", False, False
    return "通过", True, definite == len(cells)


def _cause(cid, location, mechanism, required):
    if location == "错":
        fate = "漏掉"
    elif location == "没定":
        fate = "位置没定"
    elif mechanism == "对" or (mechanism == "如实未定" and not required):
        fate = "找到"
    else:
        fate = "机制没定"
    return {"cause": cid, "location": location, "mechanism": mechanism, "fate": fate}


def _cases(decidable):
    ids = [f"XX01#{i + 1}" for i in range(len(decidable))]
    link = {
        "tag": "synthetic",
        "repeat": 1,
        "cluster": None,
        "cause_ids": ids,
        "cause_decidable": dict(zip(ids, decidable, strict=True)),
    }
    for cells, extra in product(product(CELLS, repeat=len(ids)), BOOL):
        row = {
            "run": "XX01-A",
            "json_ok": True,
            # Graders may list causes in either order. Require lookup by cause ID.
            "causes": [
                _cause(ids[i], *cells[i], decidable[i])
                for i in reversed(range(len(ids)))
            ],
            "extra": [{"object": "dummy", "kind": "无害改动"}] if extra else [],
            "extra_count": int(extra),
        }
        yield row, link, _oracle(cells, decidable, extra)


def _mistake(expected, claim):
    """Classify each mismatch once. The expected row can also be wrongly rejected."""
    if expected == claim:
        return "rejected_valid"
    if {expected[0], claim[0]} == {"部分", "错"} and expected[1:] == claim[1:]:
        return "swapped_failure_verdict"
    if expected[1] != claim[1]:
        return "wrong_pass"
    if expected[2] != claim[2]:
        return "wrong_strict_pass"
    return "wrong_verdict"


def run():
    """Only ValueError means a label was rejected. Let unexpected validator failures propagate."""
    groups, totals, errors = [], Counter(), Counter()
    for size in (1, 2):
        for decidable in product(BOOL, repeat=size):
            counts = Counter(
                cases=0,
                checks=0,
                true_accept=0,
                false_accept=0,
                true_reject=0,
                false_reject=0,
            )
            for row, link, expected in _cases(decidable):
                counts["cases"] += 1
                for claim in CLAIMS:
                    row["verdict"], row["pass"], row["strict_pass"] = claim
                    try:
                        compare_grades._labels(row, link)
                    except ValueError:
                        accepted = False
                    else:
                        accepted = True
                    correct = accepted == (claim == expected)
                    counts["checks"] += 1
                    counts[
                        ("true_" if correct else "false_")
                        + ("accept" if accepted else "reject")
                    ] += 1
                    if not correct:
                        errors[_mistake(expected, claim)] += 1
            groups.append({"decidable": list(decidable), **counts})
            totals.update(counts)
    return {
        "scope": "synthetic_v4_labels",
        "totals": dict(totals),
        "by_decidable": groups,
        "errors": dict(errors),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("grading-rule-controls.json"),
        help="New JSON file",
    )
    args = parser.parse_args(argv)
    result = run()
    try:
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            json.dump(result, stream, sort_keys=True, indent=2)
            stream.write("\n")
    except OSError as exc:
        parser.error(f"cannot create a new output file ({type(exc).__name__})")
    print(json.dumps(result["totals"], sort_keys=True))
    return int(bool(result["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
