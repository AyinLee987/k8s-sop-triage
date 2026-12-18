"""Hold input and clock fixed. Compare three explicit edits under the pinned truncator.

Each synthetic question asks whether any recommendation list receipt was seen
in the window. Character allowances are a deterministic stand-in for tokens.
A successful tool status or a marker in the footer never satisfies the question.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_exclusion_repro as fixture
from triage import holmes_io, log_funnel, log_preview, recommendation_match

_REQUIRE = fixture._require
_TARGET = r"\[Recv ListRecommendations\]"
_PLANS = ("remove", "focus", "one")
_POSITIONS = {
    "early": (0,),
    "late": (9,),
    "spread": (0, 3, 6),
    "dense": tuple(range(10)),
    "distractor": (0,),
    "missing": (),
}


def _input(name, limit):
    positions = _POSITIONS[name]
    rows = []
    for i in range(10):
        if i in positions:
            text = fixture._EVENT
        elif name == "distractor":
            text = "[Recv ListRecommendations] invalid request"
        else:
            text = "heartbeat"
        rows.append(fixture._line(70000 + i * 1000, message=text))
    return fixture._Case(tuple(rows), limit=limit)


def _inspect(text, status):
    body, footer = log_preview.split_output(text)
    _REQUIRE(footer)
    lines = body.splitlines()
    clipped = log_preview.clipped(text)
    if clipped:
        _REQUIRE(lines.pop(0) == log_preview.TRUNCATION_PREFIX)
    records = [holmes_io.parse_object(line) for line in lines]
    stamps = [r["timestamp"] for r in records]
    _REQUIRE(sorted(set(stamps)) == stamps)
    targets = [
        r["timestamp"]
        for r in records
        if recommendation_match.identifiers(r) is not None
    ]
    return {
        "status": status,
        "clipped": clipped,
        "rows": len(lines),
        "events": len(targets),
        "footer_chars": len(footer),
        "chars": len(text),
    }, lines


def _read(run):
    """Count only intact recognized JSON occurrences in the actual model message."""
    text = run.call.result.data
    _REQUIRE(
        run.reads == 2
        and run.client["result"]["data"] == text
        and run.message["content"].endswith(text)
    )
    return _inspect(text, run.call.result.status.value)


def _ablate(clip, original, delivered, budget):
    """Simulated formatter change on a copy. Never modify an actual response."""
    block = "\n\n" + "\n".join(log_funnel._HINTS)
    full = original.call.result
    body, footer = log_preview.split_output(full.data)
    if block not in footer:
        _REQUIRE("Hit display limit!" not in footer)
        return None
    _REQUIRE(footer.count(block) == 1 and full.data.count(block) == 1)
    stripped = full.data.replace(block, "")
    _REQUIRE(len(full.data) - len(stripped) == len(block))
    _REQUIRE(log_preview.split_output(stripped)[0] == body)

    def truncate(text, allowance):
        clone = type(full)(
            status=full.status, data=text, params=full.params, return_code=0
        )
        clip.truncate(
            clone,
            None,
            allowance,
            SimpleNamespace(**full.params),
            "synthetic",
            "fetch_pod_logs",
        )
        return clone.data

    _REQUIRE(truncate(full.data, budget) == delivered.call.result.data)
    result, rows = _inspect(truncate(stripped, budget), full.status.value)
    _, expanded = _inspect(truncate(full.data, budget + len(block)), full.status.value)
    _REQUIRE(expanded == rows)
    _REQUIRE(
        result["chars"] <= budget
        and rows == body.splitlines()[len(body.splitlines()) - len(rows) :]
    )
    return {k: result[k] for k in ("events", "rows", "chars")}


def _edit(case, plan):
    _REQUIRE(plan in _PLANS)
    return replace(
        case,
        exclude=None,
        include=None if plan == "remove" else _TARGET,
        limit=1 if plan == "one" else case.limit,
    )


def _grid(run, clip, name, limit):
    case = _input(name, limit)
    plain = run(case)
    start, lines = _read(plain)
    note = plain.note
    _REQUIRE(
        not lines
        and not start["clipped"]
        and start["status"] == "no_data"
        and note["events"] == len(_POSITIONS[name])
    )
    # The same fixture is used for every arm. The minimum character allowance
    # is the exact size of the original, untruncated empty page.
    floor = start["chars"]
    outputs = {}
    for plan in _PLANS:
        edit = _edit(case, plan)
        original = run(edit)
        unlimited, expected = _read(original)
        _REQUIRE(not unlimited["clipped"])
        if plan == "remove":
            _REQUIRE(unlimited["events"] == note["visible_without_exclusion"])
        outputs[plan] = []
        for budget in (floor, 1400, 4096):
            response = run(edit, budget=budget)
            result, delivered = _read(response)
            _REQUIRE(
                result["status"] == unlimited["status"]
                and result["rows"] <= unlimited["rows"]
                and delivered == expected[len(expected) - len(delivered) :]
                and result["clipped"] == (result["rows"] != unlimited["rows"])
                and result["chars"] <= budget
            )
            outputs[plan].append(
                {
                    "allowance": budget,
                    "before_clipping": unlimited["events"],
                    "without_hints": _ablate(clip, original, response, budget),
                    **result,
                }
            )
    return {
        "input": name,
        "cap": limit,
        "eligible": note["events"],
        "original_chars": floor,
        "plans": outputs,
    }


def _compare(cases, index):
    totals = {plan: Counter() for plan in _PLANS}
    for case in cases:
        for plan, counts in totals.items():
            row = case["plans"][plan][index]
            counts["controls"] += case["eligible"] == 0
            counts["positive"] += case["eligible"] > 0
            counts["recovered"] += row["events"] > 0
            counts["before_clipping"] += row["before_clipping"]
            counts["events"] += row["events"]
            counts["empty_success"] += row["status"] == "success" and not row["rows"]
            counts["lost_all_to_clipping"] += (
                bool(row["before_clipping"]) and not row["events"]
            )
            counts["lost_at_selection"] += (
                bool(case["eligible"]) and not row["before_clipping"]
            )
            stripped = row["without_hints"] or row
            counts["recovered_without_hints"] += stripped["events"] > 0
            counts["empty_success_without_hints"] += (
                row["status"] == "success" and not stripped["rows"]
            )
            _REQUIRE(stripped["events"] <= row["before_clipping"])
            _REQUIRE(row["events"] <= row["before_clipping"] <= case["eligible"])
    return totals


def reproduce(source):
    run = fixture._harness(source, True)
    clip = fixture.delivery.clipping.load(source)
    cases = [_grid(run, clip, name, limit) for name in _POSITIONS for limit in (4, 10)]
    _REQUIRE(len({case["original_chars"] for case in cases}) == 1)
    return {
        "sha": fixture.pinned.SHA,
        "synthetic": True,
        "model_calls": 0,
        "unit": "characters",
        "suggestion_chars": 2 + len("\n".join(log_funnel._HINTS)),
        "by_allowance": {
            str(b): _compare(cases, i)
            for i, b in enumerate((cases[0]["original_chars"], 1400, 4096))
        },
        "cases": cases,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(reproduce(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - never include upstream messages
        parser.exit(2, "Could not verify the pinned display budgets.\n")
