"""Find indistinguishable log handoffs with different answers or coverage labels."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path

from scripts import log_page_support as study
from triage.redecision import require


def _groups(rows, known_clock):
    require(type(known_clock) is bool)
    groups = defaultdict(list)
    for i, (text, precise, truth, covered) in enumerate(rows):
        require(type(text) is str and text and type(precise) is bool and type(covered) is bool)
        key = (text.encode("utf8"), precise if known_clock else None)
        groups[key].append((truth, covered, i))
    return list(groups.values())


def scoring_mask(rows, *, known_clock=False):
    """Offline only. Block conflicting labels per task. No conflict does not certify an answer."""
    rows = tuple(rows)
    result = [{} for _ in rows]
    for group in _groups(rows, known_clock):
        for k, label in enumerate(("answer", "coverage")):
            consistent = len({row[k] for row in group}) == 1
            for _, _, i in group:
                result[i][label] = consistent
    return result


def collisions(rows, *, known_clock=False):
    """Bound forced-choice errors over the enumerated cases. A unique label is not proof."""
    groups = _groups(rows, known_clock)
    result = {"cases": sum(map(len, groups)), "distinct": len(groups)}
    for k, label in enumerate(("answer", "coverage")):
        counts = [Counter(row[k] for row in group) for group in groups]
        mixed = [c for c in counts if len(c) > 1]
        result[label] = {
            "conflicting_groups": len(mixed),
            "underdetermined": sum(c.total() for c in mixed),
            "min_errors": sum(c.total() - max(c.values()) for c in mixed),
        }
    return result


def _packets(apis, inside, precise, early):
    lab = study.lab
    api = apis[0]
    truth = lab._TWO if inside else lab._ONE
    wide, narrow = study.queries(True)
    _, rows = lab.read(api, wide, 1)
    require(lab.target(rows, "short") == list(truth))
    require(len(rows) == 3 + int(early))
    require(any(r["attempt_id"] == "d93" for r in rows) == early)
    require(study.evidence(apis, wide, 1, precise, truth)["supports"])
    page = study.evidence(apis, narrow, 1, precise, truth)
    require(
        page
        == {"supports": precise, "missing_id": inside and not precise, "early_row": early and not precise}
    )
    yield "narrow", study.hand.packet(api, False, False), page["supports"]
    for wide_first in (True, False):
        order = "wide_first" if wide_first else "narrow_first"
        for name, make in (
            ("plain", study.packet),
            ("boundary", study.boundary_packet),
            ("full", study.guided_packet),
        ):
            yield order + "/" + name, make(api, wide_first), page["supports"]


def _run(source, argument_source, early):
    lab = study.lab
    cases = defaultdict(list)
    fixtures = {
        (precise, inside): lab.fixture(source, argument_source, "short", inside, precise=precise, early=early)
        for precise, inside in product((False, True), repeat=2)
    }
    for (precise, inside), api in fixtures.items():
        truth = lab._TWO if inside else lab._ONE
        for key, text, covered in _packets((api, fixtures[precise, not inside]), inside, precise, early):
            cases[key].append((text, precise, truth, covered))
    require(len(cases) == 7 and all(len(rows) == 4 for rows in cases.values()))
    results = {}
    for clock, known in (("hidden", False), ("given", True)):
        scores = {k: collisions(v, known_clock=known) for k, v in cases.items()}
        for k, rows in cases.items():
            mask = scoring_mask(rows, known_clock=known)
            for label in ("answer", "coverage"):
                require(sum(not m[label] for m in mask) == scores[k][label]["underdetermined"])
        narrow = scores.pop("narrow")
        pair = next(iter(scores.values()))
        require(len(scores) == 6 and all(v == pair for v in scores.values()))
        require(narrow["answer"]["min_errors"] == 1 and pair["answer"]["min_errors"] == 0)
        for view in (narrow, pair):
            require(view["coverage"]["min_errors"] == int(not early and not known))
        results[clock] = {"narrow_only": narrow, "each_pair_condition": pair}
    return results


def run(source, argument_source=None):
    return {
        "with_early_row": _run(source, argument_source, True),
        "without_early_row": _run(source, argument_source, False),
        "pairs_per_clock_and_snapshot": 6,
        "live_model_calls": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--argument-source", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.source, args.argument_source), sort_keys=True))
