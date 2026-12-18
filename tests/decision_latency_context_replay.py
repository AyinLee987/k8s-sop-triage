"""Replay local wording previews. Emit positions and counts, never response text or grades."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import decision_text, grading_feedback, holmes_io, trajectory

_PHRASE = "与延迟无关"
_CONTROL = "与日志无关"


def _require(ok):
    if not ok:
        raise ValueError("unexpected replay material")


def _positions(preview):
    """The UI flags the whole evidence field, not an individual evidence string."""
    context = preview.summary["context"]
    fields = {
        f"{item['item']}.{field}"
        for item in context["items"]
        for field, markers in item["markers"].items()
        if "no_effect" in markers
    }
    return fields | {k for k, markers in context["report"].items() if "no_effect" in markers}


def _targets(history, pending, prompt, preview):
    report = trajectory.parse_report({"result": preview.content})
    root = preview.summary["context"]["field"].removesuffix(".explains")
    index = int(root.split(".")[1])
    evidence = report["root_causes"][index]["evidence"]
    (line,) = [i for i, text in enumerate(evidence) if _PHRASE in text]
    _require(_PHRASE in report["explanation"] and pending["content"].count(_PHRASE) == 2)
    original = _positions(preview)
    rows = []
    for field, source, split in (
        (root + ".evidence", f"{root}.evidence[{line}]", str.partition),
        ("explanation", "explanation", str.rpartition),
    ):
        # Change one occurrence in the original pending answer and redo the full eligibility check.
        left, _, right = split(pending["content"], _PHRASE)
        changed = {**pending, "content": left + _CONTROL + right}
        control = decision_text.preview(history, changed, prompt=prompt)
        _require(control and control.summary["span"] == preview.summary["span"])
        checked = trajectory.parse_report({"result": control.content})
        if field == "explanation":
            checked["explanation"] = checked["explanation"].replace(_CONTROL, _PHRASE)
        else:
            entries = checked["root_causes"][index]["evidence"]
            entries[line] = entries[line].replace(_CONTROL, _PHRASE)
        _require(holmes_io._same_json(report, checked))
        after = _positions(control)
        _require(original - {field} == after - {field})
        rows.append(
            {"source": source, "field": field, "original": field in original, "control": field in after}
        )
    return rows


def run():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(len(paths) == 24 and tuple(p.name for p in paths) == trajectory_cost.FILES)
    targets = []
    previews = 0
    for path in paths:
        record = holmes_io.read_response(path)
        _require(not grading_feedback.FIELDS.intersection(record) and record.get("num_compactions") == 0)
        messages = holmes_io.evidence_history(record)
        pending = {k: v for k, v in messages[-1].items() if k != "token_count"}
        preview = decision_text.preview(messages[:-1], pending, prompt=record["prompt"])
        if preview:
            previews += 1
            if _PHRASE in preview.content:
                targets.extend(_targets(messages[:-1], pending, record["prompt"], preview))
    _require(len(targets) == 2)
    return {
        "screened": len(paths),
        "previews": previews,
        "original_hits": sum(r["original"] for r in targets),
        "control_hits": sum(r["control"] for r in targets),
        "targets": targets,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # Never include private archive data in a traceback.
        sys.exit("Could not verify latency context replay.")
