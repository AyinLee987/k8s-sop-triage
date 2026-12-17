"""Compare frozen issue-time candidates with the original FL outcomes, only in aggregate."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256

from scripts import (
    coach_coverage,
    dispatch_budget,
    review_queue,
    review_queue_audit,
    trajectory_cost,
)
from triage import dispatch_budget as policy
from triage import grading_feedback, holmes_io

_PROFILES = ("caller", "fields", "fields_isolated", "all", "all_isolated")
_ROUTES = ("candidate", "syntax", "manual", "preview", "other")


def _require(ok):
    if not ok:
        raise ValueError("cannot compare the frozen cohort")


def _freeze(raw):
    _require(not grading_feedback.FIELDS.intersection(raw))
    _require(type(raw.get("num_compactions", 0)) is int and not raw.get("num_compactions"))
    events = dispatch_budget.scan(holmes_io.evidence_history(raw))
    flags = {
        name: policy.first(events, name.split("_")[0], isolated=name.endswith("_isolated")) is not None
        for name in _PROFILES
    }
    queue = review_queue.freeze(raw)
    _require(queue["group"] not in ("invalid", "feedback", "unverified"))
    hints = [h for h in queue["hints"] if h["confirmed"]]
    if flags["all"]:
        route = "candidate"
    elif queue["group"] == "syntax":
        route = "syntax"
    elif queue["group"] == "tools" and hints:
        route = "preview" if any(h["action"] == "preview" for h in hints) else "manual"
    else:
        route = "other"
    usage, _ = trajectory_cost.audit(raw)
    return {
        "flags": flags,
        "route": route,
        "total_tokens": usage["total_tokens"],
        "manual_codes": [h["code"] for h in hints] if route == "manual" else [],
    }


def summarize(screens, labels):
    _require(screens.keys() == labels.keys() and screens)
    _require(all(type(label["passed"]) is bool for label in labels.values()))
    _require(
        all(
            r["route"] in _ROUTES and r["flags"]["all"] == (r["route"] == "candidate") for r in screens.values()
        )
    )

    def select(names):
        return coach_coverage._counts(list(names), labels)

    profiles = {k: select(n for n, r in screens.items() if r["flags"][k]) for k in _PROFILES}
    routes = {k: select(n for n, r in screens.items() if r["route"] == k) for k in _ROUTES}
    manual = Counter(code for r in screens.values() if r["route"] == "manual" for code in r["manual_codes"])
    return {
        "cohort": select(screens),
        "profiles": profiles,
        "routes": routes,
        "outside": select(n for n, r in screens.items() if r["route"] != "candidate"),
        "manual_codes": dict(manual),
    }


def _screens(freeze):
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(files and tuple(p.name for p in files) == trajectory_cost.FILES and len(set(files)) == len(files))
    screens, digests = {}, {}
    for path in files:
        payload = holmes_io.read_payload(path)
        screens[path.name] = freeze(holmes_io.parse_object(payload))
        digests[path.name] = sha256(payload).hexdigest()
    return screens, digests


def _checked(freeze):
    screens, digests = _screens(freeze)
    # No screen or routing decision has access to a grade, question number or blind key.
    labels, checks = review_queue_audit.checked_grades(screens, digests, verify_snapshot=True)
    return screens, labels, checks


def collect():
    screens, labels, checks = _checked(_freeze)
    return {"version": 1, **checks, **summarize(screens, labels)}


def render(data):
    counts = data["cohort"]
    lines = [
        f"按原成绩核对 {counts['runs']} 份调查，{counts['passed']} 份通过，{counts['failed']} 份未通过。",
        "按每次调查中第一个可改的请求统计，以下候选范围相互重叠。",
        "候选范围    题数    调查    原通过    原未通过",
    ]
    for key in _PROFILES:
        row = data["profiles"][key]
        lines.append(f"{key}    {row['questions']}    {row['runs']}    {row['passed']}    {row['failed']}")
    lines.append("未出现任何可改请求的调查，按原复核提示互斥分组。")
    for key, name in (
        ("syntax", "格式草稿"),
        ("manual", "回包后仅可提示复核"),
        ("preview", "回包后可预览"),
        ("other", "其余，包括结论边界不明"),
    ):
        row = data["routes"][key]
        lines.append(f"{name}共 {row['runs']} 份，原通过 {row['passed']} 份，原未通过 {row['failed']} 份。")
    lines.append("这是事后覆盖统计，不能把原失败归因于某次请求，也不能估算纠错后的通过率。")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = collect()
        print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else render(report))
    except Exception:  # noqa: BLE001 - no local records in errors
        parser.exit(2, "Could not bind the original FL outcomes.\n")


if __name__ == "__main__":
    main()
