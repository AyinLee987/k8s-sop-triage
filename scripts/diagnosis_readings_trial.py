"""Can a second punctuation fault make a mistaken list merge look repairable?

Use only strict parsed FL reports for mutations. All changes and comparisons stay in memory.
"""

from __future__ import annotations

import json
from collections import Counter

from scripts import diagnosis_replay, trajectory_cost
from triage import diagnosis_draft, diagnosis_readings, holmes_io

_MARK = '标出"格式对照"文字'
_ESCAPED = json.dumps(_MARK, ensure_ascii=False)[1:-1]


def _require(value):
    if not value:
        raise ValueError("invalid punctuation control")


def _control(report):
    original = {**report, "explanation": report["explanation"] + _MARK}
    encoded = json.dumps(original, ensure_ascii=False, allow_nan=False)
    _require(encoded.count(_ESCAPED) == 1 and _MARK not in encoded)
    fence = chr(96) * 3
    clean = fence + "json\n" + encoded + "\n" + fence
    _require(holmes_io.diagnosis_block(clean) == (original, "complete"))
    return original, clean, clean.replace(_ESCAPED, _MARK)


def study(texts):
    counts = Counter()
    for text in texts:
        counts["answers"] += 1
        original, status = holmes_io.diagnosis_block(text)
        if info := diagnosis_readings.summarize(text):
            counts["original_previews"] += 1
            counts["original_bodies"] += info["bodies"]
            counts["original_readable_variants"] += info["whole_answers"]
            counts["original_with_varying_list"] += int(bool(info["varying_lists"]))
        if status != "complete" or not diagnosis_draft._v4(original):
            continue
        target, clean, damaged = _control(original)
        _require(not diagnosis_readings.summarize(clean))
        control = diagnosis_draft.suggest(damaged)
        _require(control and diagnosis_replay._score(clean, target, damaged, control) == "restored")
        _require(
            diagnosis_readings.summarize(damaged) == {"bodies": 1, "whole_answers": 1, "varying_lists": []}
        )
        counts["strict_controls"] += 1
        affected = False
        for key, broken in diagnosis_replay._variants(clean):
            if key not in diagnosis_replay._LINKS:
                continue
            counts["damaged_separators"] += 1
            _require(diagnosis_draft.suggest(broken) is None)
            doubled = broken.replace(_ESCAPED, _MARK)
            _require(doubled != broken and holmes_io.diagnosis_block(doubled)[1] == "malformed")
            note = diagnosis_draft.suggest(doubled)
            if not note:
                counts["no_preview"] += 1
                continue
            affected = True
            variants = list(diagnosis_readings._readings(doubled, note))
            _require(variants and all(readable for _, readable in variants))
            counts["preview"] += 1
            # The all-escaped variant is the pre-existing punctuation hypothesis.
            counts["wrong_if_accept_all_escapes"] += int(not holmes_io._same_json(variants[0][0], target))
            counts["original_in_alternatives"] += int(any(holmes_io._same_json(v, target) for v, _ in variants))
            summary = diagnosis_readings.summarize(doubled)
            _require(summary and summary["bodies"] == len(variants))
            counts["flagged_list_difference"] += int(bool(summary["varying_lists"]))
        counts["affected_controls"] += int(affected)
    return dict(counts)


def main():
    try:
        paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
        _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
        result = study(holmes_io.read_response(p)["result"] for p in paths)
        print(json.dumps(result, allow_nan=False, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, OverflowError):
        raise SystemExit("Could not compare punctuation hypotheses.") from None


if __name__ == "__main__":
    main()
