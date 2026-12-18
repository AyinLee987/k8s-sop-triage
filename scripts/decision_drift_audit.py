"""Post hoc coverage on pinned FL histories, never a ground truth for error steps."""

from __future__ import annotations

import json
import sys
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import compare_grades, redecision, review_audit, trajectory_cost
from triage import decision_drift, holmes_io
from triage.redecision import require


def screen(messages):
    view = decision_drift.locate(messages, compacted=False)
    require(view and view["last"] == "answer")
    errors = view["first_error"]
    events = view["first"]
    return {
        "tool_error": bool(errors),
        "preview": bool(view["first_preview"]),
        "conflict": bool(events),
        "syntax": bool(view["syntax"]),
        "issue": bool(view["first_issue"]),
        "tool_conflict": any(e["issued"] is not None for e in events),
        "report_conflict": any(e["issued"] is None for e in events),
    }


def compare(frozen, passed):
    require(bool(frozen) and frozen.keys() == passed.keys())
    require(all(type(p) is bool for p in passed.values()))
    profiles = ("tool_error", "preview", "conflict", "tool_conflict", "report_conflict", "syntax", "issue")
    for flags in frozen.values():
        require(flags.keys() == set(profiles) and all(type(x) is bool for x in flags.values()))
        require(flags["tool_conflict"] + flags["report_conflict"] == int(flags["conflict"]))
        require(flags["issue"] == (flags["conflict"] or flags["syntax"]))

    def breakdown(names):
        failures = {name for name in names if not passed[name]}
        return {
            "runs": len(names),
            "question_count": len({name.partition("-")[0] for name in names}),
            "passed": len(names) - len(failures),
            "failed": len(failures),
        }

    table = {"total": breakdown(frozen)}
    for profile in profiles:
        table[profile] = breakdown([name for name in frozen if frozen[name][profile]])
    table["not_flagged"] = breakdown([name for name in frozen if not frozen[name]["conflict"]])
    table["syntax_only"] = breakdown(
        [name for name in frozen if frozen[name]["issue"] and not frozen[name]["conflict"]]
    )
    table["no_issue"] = breakdown([name for name in frozen if not frozen[name]["issue"]])
    return table


def collect():
    # Check the fixed input manifest, freeze ALL predictions, and only then read labels.
    files = trajectory_cost.FILES
    frozen = {name + ".json": screen(messages) for name, messages, _ in redecision.histories()}
    require(tuple(frozen) == files)
    grades, key = compare_grades.load(review_audit.GRADES / "grades_final.json")
    checked = review_audit.match(list(grades.values()), key, files)
    digests = 0
    for link in key.values():
        if "answer_sha256" in link:
            name = Path(link["answer_file"].replace("\\", "/")).name
            require(name in frozen)
            payload = holmes_io.read_payload(trajectory_cost.DEFAULT / name)
            require(sha256(payload).hexdigest() == link["answer_sha256"])
            digests += 1
    return {
        "version": 1,
        "source_digests_in_key": digests,
        "coverage": compare(frozen, {name: row["passed"] for name, row in checked.items()}),
    }


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False))
    except Exception:  # noqa: BLE001 - never disclose learning records in exception text
        sys.exit("Cannot verify the learning cohort and frozen grades.")
