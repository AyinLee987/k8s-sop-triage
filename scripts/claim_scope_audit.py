"""Local learning-set audit of *where* reviews point. Never edit a grade or a diagnosis.

Build all review outputs first, without any label or scenario argument. Only
then join the frozen assessor's extras to unambiguous service mentions. A name
match alone says nothing about whether the reviewer's reasoning is correct.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import compare_grades, review_audit, trajectory_cost
from triage import (
    frontend_failures,
    grading,
    holmes_io,
    log_coverage,
    reported_series,
    symptom_scope,
    trajectory,
    wording,
)
from triage.boutique import SERVICES

VIEWS = ("all_roots", "all_secondary", "finding", "separate", "draft")


def _require(condition):
    if not condition:
        raise ValueError("inconsistent claim audit inputs")


_SUBJECT = re.compile(
    r"(?P<head>[^()（）\r\n]+?)(?: *(?:\([^()（）\r\n]+\)|（[^()（）\r\n]+）))?",
    re.ASCII,
)
_INVENTORY = re.compile(
    r"(?:boutique/)?(?:(?:deployments?|service|statefulset|deployment\+pod|pod\+deployment|pod)/)?([a-z0-9-]+)",
    re.ASCII | re.IGNORECASE,
)


def _resolution(obj, pods):
    """Associate by name only, not causal credit, ownership or intent."""
    if obj in SERVICES:
        return "literal"
    named = trajectory.services(obj)
    if len(named) != 1 or not (match := _SUBJECT.fullmatch(obj.strip())):
        return "unresolved"
    main = match["head"]
    subject = named[0]
    if (m := _INVENTORY.fullmatch(main)) and m[1] == subject:
        return "qualified"
    if (
        re.fullmatch(
            r"boutique/pod/" + re.escape(subject) + r"-[a-z0-9]{8,10}-[a-z0-9]{5}",
            main,
            re.ASCII | re.IGNORECASE,
        )
        and main.split("/")[-1] in pods
    ):
        return "queried_pod"
    return "unresolved"


def screen(raw):
    """Freeze candidates using local checks that do not require any private sample."""
    _require(not raw.get("route_counts"))
    trace = trajectory.review(raw)
    open_report = trace["state"] in ("review", "no_flags")
    draft = wording.plan(
        raw, trace, reported_series.inspect(raw, trace), log_coverage.inspect(raw, trace), None
    )
    # Rebuild from the original and compare the exact fields. Never export text.
    preview = wording.preview(raw, draft)
    edits = (draft or {}).get("edits", [])
    _require([c["field"] for c in (preview or {}).get("fields", [])] == [e["field"] for e in edits])
    proposed = {e["field"] for e in edits}
    separate = symptom_scope.inspect(raw, trace, frontend_failures.evidence(raw, trace["events"]))["separate"]
    roots = []
    report = trajectory.parse_report(raw)
    if open_report:
        _require(report is not None)
        arguments = {}
        _require(trajectory.observation_events(raw, log_args=arguments) is not None)
        pods = {
            args["pod_name"]
            for args in arguments.values()
            if args.get("namespace") == "boutique" and isinstance(args.get("pod_name"), str)
        }
        for claim in trace["claims"]:
            cid = claim["id"]
            if not cid.startswith("root_causes."):
                continue
            obj = report["root_causes"][int(cid.split(".")[1])]["object"]
            found = [f for f in trace["findings"] if f["claim"] == cid]
            roots.append(
                {
                    "claim": cid,
                    "services": trajectory.services(obj),
                    "resolution": _resolution(obj, pods),
                    "role": claim["role"],
                    "findings": sorted({f["code"] for f in found}),
                    "calls": sorted({c for f in found for c in f["calls"]}),
                    "separate": any(item["claim"] == cid for item in separate),
                    "draft": cid + ".explains" in proposed,
                }
            )
    _require({r["claim"] for r in roots if r["separate"]} == {s["claim"] for s in separate})
    _require(sum(r["draft"] for r in roots) == sum(p.startswith("root_causes.") for p in proposed))
    return {
        "state": trace["state"],
        "parsed": report is not None,
        "report_turn": trace.get("turns"),
        "roots": roots,
        "text_edits": len(edits),
        "root_actions": sum(f["action"] in ("qualify", "reopen") for f in trace["findings"]),
    }


def _services(extras, roots):
    """Match only one-to-one service names, never by position, role, substring or explanation."""
    labels = Counter()
    for e in extras:
        labels.update(trajectory.services(e["object"]))
    mentions = Counter(s for root in roots for s in root["services"])
    plain = {e["object"] for e in extras if e["object"] in SERVICES}
    return {s for s in plain if labels[s] == mentions[s] == 1}


def _paired(trace, grade, link):
    extras = grade["extra"]
    by_name = _services(extras, trace["roots"])
    roots = []
    for root in trace["roots"]:
        services = root["services"]
        roots.append(
            {
                **root,
                "same_service": root["resolution"] != "unresolved"
                and len(services) == 1
                and services[0] in by_name,
            }
        )
    # Sensitivity only. Removing ALL extra labels cannot fix a wrong
    # mechanism or location. No assumption about the effect of a text edit.
    low, high = grading.pass_bounds({**grade, "extra": [], "extra_count": 0}, link)
    blockers = Counter()
    for item in grade["causes"]:
        if item["location"] != "对":
            blockers["location"] += 1
        elif grading.cause_credit(item, link) is False:
            blockers["mechanism"] += 1
        elif grading.cause_credit(item, link) is None:
            blockers["uncertain"] += 1
    return {
        **trace,
        "roots": roots,
        "original_pass": grade["pass"],
        "grader_json_ok": grade["json_ok"],
        "extras": len(extras),
        "unlinked_extras": len(extras) - sum(r["same_service"] for r in roots),
        "other_limits": dict(blockers),
        "without_extras": [low, high],
    }


def _selected(root, view):
    if view == "all_roots":
        return True
    if view == "all_secondary":
        return root["role"] == "secondary"
    if view == "finding":
        return bool(root["findings"])
    return root[view]


def _counts(pairs, view):
    selected = {name: [r for r in row["roots"] if _selected(r, view)] for name, row in pairs.items()}
    hits = {name: sum(r["same_service"] for r in group) for name, group in selected.items()}
    return {
        "runs": sum(bool(v) for v in selected.values()),
        "questions": len({name.split("-")[0] for name, v in selected.items() if v}),
        "original_pass_runs": sum(bool(v) and pairs[name]["original_pass"] for name, v in selected.items()),
        "items": sum(map(len, selected.values())),
        "unknown_subject": sum(r["resolution"] == "unresolved" for subset in selected.values() for r in subset),
        "overlaps_draft": sum(r["draft"] for subset in selected.values() for r in subset),
        "items_same_service": sum(hits.values()),
        "items_without_match": sum(map(len, selected.values())) - sum(hits.values()),
        "questions_with_match": len({name.split("-")[0] for name, count in hits.items() if count}),
        "runs_all_extras_matched": sum(
            count > 0 and count == pairs[name]["extras"] for name, count in hits.items()
        ),
    }


def pair(frozen, grades, key, *, files):
    """Labels are read on the evaluation side only, after candidate selection."""
    _require(set(frozen) == set(files) and len(frozen) == len(files))
    checked = review_audit.match(list(grades.values()), key, files)
    by_file = {
        f"{grading.question(row['run'])}-r{key[row['run']]['repeat']}.json": row for row in grades.values()
    }
    _require(checked.keys() == by_file.keys() == frozen.keys())
    pairs = {}
    for filename in files:
        grade = by_file[filename]
        trace, digest = frozen[filename]
        link = key[grade["run"]]
        _require(link.get("answer_sha256", digest) == digest)
        pairs[filename[:-5]] = {**_paired(trace, grade, link), "source_digest_checked": "answer_sha256" in link}
    rows = list(pairs.values())
    extras = [row for row in rows if row["extras"]]
    _require(not any(row["original_pass"] or row["unlinked_extras"] < 0 for row in extras))
    return {
        "version": 1,
        "runs": len(rows),
        "source_digests_checked": sum(row["source_digest_checked"] for row in rows),
        "unknown_role": sum(r["role"] == "unknown" for row in rows for r in row["roots"]),
        "resolution": dict(Counter(r["resolution"] for row in rows for r in row["roots"])),
        "linked_by": dict(Counter(r["resolution"] for row in rows for r in row["roots"] if r["same_service"])),
        "questions": len({n.split("-")[0] for n in pairs}),
        "original_pass": sum(row["original_pass"] for row in rows),
        "grader_json_ok": sum(row["grader_json_ok"] for row in rows),
        "parsed": sum(row["parsed"] for row in rows),
        "abstained": sum(row["state"] == "abstain" for row in rows),
        "abstained_pass": sum(row["state"] == "abstain" and row["original_pass"] for row in rows),
        "extra_runs": len(extras),
        "extra_items": sum(row["extras"] for row in extras),
        "unlinked_extras": sum(row["unlinked_extras"] for row in extras),
        "text_edits": sum(row["text_edits"] for row in rows),
        "text_edit_runs": sum(bool(row["text_edits"]) for row in rows),
        "text_edit_pass_runs": sum(row["original_pass"] and bool(row["text_edits"]) for row in rows),
        "actions_allowed": sum(row["root_actions"] for row in rows),
        "extra_runs_if_all_extras_ignored": [sum(row["without_extras"][i] for row in extras) for i in range(2)],
        "views": {name: _counts(pairs, name) for name in VIEWS},
        "by_run": pairs,
    }


def collect():
    frozen = {}
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        payload = path.read_bytes()
        frozen[path.name] = screen(holmes_io.parse_object(payload)), sha256(payload).hexdigest()
    grades, key = compare_grades.load(review_audit.GRADES / "grades_final.json")
    return pair(frozen, grades, key, files=trajectory_cost.FILES)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("use a new filename")
    try:
        result = collect()
        body = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(body)
    except (OSError, TypeError, KeyError, ValueError, RecursionError, IndexError):
        cli.exit(2, "Cannot verify claim audit or write the report.\n")
    print(json.dumps({k: v for k, v in result.items() if k not in ("by_run", "views")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
