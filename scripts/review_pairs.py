"""Compare independent judgments on a local trajectory_review batch. Never infer a grade or call a model."""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import uuid
from collections import Counter
from itertools import combinations
from pathlib import Path
from statistics import mean
from unicodedata import normalize

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.review_worker import prompt
from scripts.trajectory_draft import verified_previews
from scripts.trajectory_review import write
from triage import claim_focus, tool_localization
from triage.holmes_io import read_response
from triage.reviewer import candidate, digest, packet, propose, recover_reply
from triage.trajectory import parse_report, review


def require(ok):
    if not ok:
        raise ValueError("mismatched evaluation input")


def _id():
    return uuid.uuid4().hex


def _view(answer, *, explanations=False):
    """Same projection for every arm. Do not export model messages, evidence_calls or internal metadata."""
    require(isinstance(answer, dict) and parse_report({"answer": answer}) is not None)
    out = {}
    roots = "object role mechanism confidence cause"
    if explanations:
        roots += " explains"
        if isinstance(answer.get("explanation"), str):
            out["explanation"] = answer["explanation"]
    for section, fields in (("root_causes", roots), ("not_causes", "object why")):
        out[section] = [
            {k: claim[k] for k in fields.split() if isinstance(claim.get(k), str)}
            for claim in answer.get(section, [])
        ]
    out["unexplained"] = [v for v in answer.get("unexplained", []) if isinstance(v, str)]
    return out


def _suspects(trace):
    """Keep all ties at the earliest suspect turn. Never count a later control as the error."""
    options = []
    for f in trace["findings"]:
        if f["code"] not in {"invalid_log_arguments", "literal_log_parameter", "log_parameter_retry"}:
            continue
        for call in f["calls"]:
            e = trace["events"][call - 1]
            retry = f["code"] == "log_parameter_retry"
            if retry and e.get("retry_call") not in f["calls"]:
                continue
            visible = e.get("retry_visible_from") if retry else e["visible_from"]
            if e["turn"] and visible:
                options.append({"turn": e["turn"], "call": call, "visible_from": visible, "code": f["code"]})
    earliest = min((o["turn"] for o in options), default=None)
    return [o for o in options if o["turn"] == earliest]


def _read_dir(folder, index, *, receipts=False):
    require(folder.is_dir() and not folder.is_symlink())
    rows = {}
    for path in folder.iterdir():
        if not receipts and path.name == "summary.json":
            continue
        require(path.name == f"{path.stem}.json" and path.stem in index)
        item = read_response(path)
        if receipts:
            require(item["digest"] == index[path.stem]["digest"] and type(item["model_requested"]) is bool)
        rows[path.stem] = item
    if not receipts and (rows or (folder / "summary.json").exists()):
        summary = read_response(folder / "summary.json")
        require(all(type(summary[k]) is int for k in ("runs", "received", "missing", "proposed")))
        require(summary["runs"] == len(index) and summary["received"] == len(rows))
        require(summary["missing"] == len(index) - len(rows))
        require(summary["proposed"] == sum(r["state"] == "proposed" for r in rows.values()))
    return rows


def _changed(item, entry):
    require(item["packet_digest"] == entry["digest"] and item["original_unchanged"] is True)
    require(item["state"] in ("proposed", "unchanged") and isinstance(item["changes"], list))
    changed = item["state"] == "proposed"
    require(changed == bool(item["changes"]) == (item["suggested_answer"] is not None))
    require(not changed or entry["state"] == "review")
    return changed


def _codes(rows):
    return {code for r in rows.values() for code in [r["original"], *(a["code"] for a in r["arms"].values())] if code}


def _wording_view(raw, preview):
    """Project freshly verified text edits onto a new blind view, never onto the investigation."""
    require(preview["record_digest"] == digest(raw) and preview["fields"])
    view = _view(parse_report(raw), explanations=True)
    seen = set()
    for change in preview["fields"]:
        field = change["field"]
        require(field not in seen)
        seen.add(field)
        if field == "explanation":
            item, key = view, field
        else:
            match = re.fullmatch(r"(root_causes|not_causes)\.([0-9]+)\.(explains|why)", field)
            require(match and (match[1], match[3]) in (("root_causes", "explains"), ("not_causes", "why")))
            item, key = view[match[1]][int(match[2])], match[3]
        require(item[key] == change["before"] and isinstance(change["after"], str) and item[key] != change["after"])
        item[key] = change["after"]
    return view


def _scope_view(raw, preview):
    """Try a different classification on a fresh display copy. Never grant an edit to a worker."""
    if not preview:
        return None
    require(preview["record_digest"] == digest(raw))
    focus = claim_focus.project(raw)
    if focus["state"] != "separated":
        return None
    failure = focus["failure"]
    view = _view(parse_report(raw), explanations=True)
    roots = view["root_causes"]
    if len(roots) != 2 or [r.get("role") for r in roots] != ["primary", "secondary"]:
        return None
    if failure["claim"] != "root_causes.1" or failure["field"] != "root_causes.1.explains":
        return None
    edits = [e for e in preview["fields"] if e["field"] == failure["field"]]
    if len(edits) != 1 or edits[0]["before"] != roots[-1].get("explains"):
        return None

    roots.pop()
    # A remaining reference to the original numbering would be misleading.
    reference = (
        r"(?:根因|原因|(?:root\s+)?cause)[\s:#(\[【]*[二2]|次要(?:根因|原因)"
        r"|第\s*[二2]\s*(?:项|(?:[个条种]\s*)?(?:根因|原因))|root_causes\s*[.\[]"
    )
    for text in (view.get("explanation", ""), *view["unexplained"], *roots[0].values(),
                 *(value for item in view["not_causes"] for value in item.values())):
        if re.search(reference, normalize("NFKC", text), re.IGNORECASE):
            return None
    note = (
        f"前端日志中有 {failure['count']} 笔 {failure['method']} {failure['path']} 返回 500。"
        f"报告提到的 {failure['reported_service']} 是否涉及这些失败、是否影响慢下单，仍待核实。"
    )
    if note in view["unexplained"]:
        return None
    view["unexplained"].append(note)
    require(parse_report({"answer": view}) is not None)
    return view


def _register(arm, view, row, codes, answers, alias, include_reports):
    signature = digest(view)
    code = codes.setdefault(signature, _id())
    arm.update(state="changed" if code != row["original"] else "unchanged", code=code, report_digest=signature)
    if include_reports:
        answers[code] = {"question": alias, "report": view}


def prepare(
    batch, out, *, reconciled=None, receipts=None, source=None, tool_evidence=False, wording=False,
    scope_trial=False, sample_dir=None
):
    require(type(tool_evidence) is bool and (not tool_evidence or source is not None))
    require(type(wording) is bool and (not wording or source is not None))
    require(type(scope_trial) is bool and (not scope_trial or source is not None))
    expanded = wording or scope_trial
    require(expanded or sample_dir is None)
    if expanded:
        index, previews = verified_previews(source, batch, sample_dir=sample_dir)
    else:
        index = read_response(batch / "local/index.json")
    require(index and all(re.fullmatch("[a-f0-9]{32}", t) for t in index))
    reconciled, receipts = reconciled or {}, receipts or {}
    require("baseline" not in reconciled and receipts.keys() <= reconciled.keys())
    require(not wording or "wording" not in reconciled)
    require(not scope_trial or "scope_trial" not in reconciled)
    require(all(re.fullmatch("[a-z][a-z0-9_-]{0,31}", name) for name in reconciled))
    arms = {name: _read_dir(folder, index) for name, folder in reconciled.items()}
    requests = {name: _read_dir(folder, index, receipts=True) for name, folder in receipts.items()}
    answers, rows, questions, seen = {}, {}, {}, set()
    for ticket, entry in index.items():
        match = re.fullmatch(r"(FL[0-9]+)-r([1-9][0-9]*)\.json|(incident|trace)\.json", entry["source"])
        require(match and entry["source"] not in seen)
        seen.add(entry["source"])
        question = match[1] or match[3]
        alias = questions.setdefault(question, _id())
        task, _ = prompt(batch / "packets" / f"{ticket}.json")
        trace = task["trace"]
        require(task["digest"] == entry["digest"] and trace["state"] == entry["state"])
        blocked = trace["state"] in ("abstain", "record_only")
        row = {
            "source": entry["source"], "question": question, "state": trace["state"],
            "digest": entry["digest"], "record_digest": entry["record_digest"], "turns": trace.get("turns"),
            "tool_turns": sorted({e["turn"] for e in trace["events"] if e["turn"]}),
            "suspects": [] if blocked else _suspects(trace), "original": None, "arms": {},
        }
        rows[ticket] = row
        codes = {}
        if source is not None:
            path = source / entry["source"] if source.is_dir() else source
            require(not source.is_symlink() and path.name == entry["source"])
            raw = read_response(path)
            require(digest(raw) == entry["record_digest"] and packet(review(raw), ticket) == task)
            if tool_evidence:
                found = tool_localization.locate(raw)
                row["tool_evidence"] = {k: found[k] for k in ("state", "first", "first_visible")}
                row["call_turns"] = [event["turn"] for event in trace["events"]]
        if not blocked:
            original = row["original"] = _id()
            if source is not None:
                view = _view(parse_report(raw), explanations=expanded)
                codes[digest(view)] = original
                answers[original] = {"question": alias, "report": view}
        folder = batch / "local" / ticket
        local = read_response(folder / "candidate.json")
        require(type(entry["baseline_edits"]) is int and len(local["changes"]) == entry["baseline_edits"])
        if source is not None:
            baseline = propose(task)
            decision = folder / "baseline.json"
            if decision.exists() or decision.is_symlink():
                require(digest(read_response(decision)) == digest(baseline))
        for name in ("baseline", *arms):
            item = local if name == "baseline" else arms[name].get(ticket)
            requested = False if name == "baseline" else requests.get(name, {}).get(ticket, {}).get("model_requested")
            arm = {"code": None, "received": item is not None, "request_reserved": requested}
            row["arms"][name] = arm
            changed = item is not None and _changed(item, entry)
            if source is not None and item is not None:
                reply = baseline if name == "baseline" else recover_reply(task, item["changes"])
                require(digest(item) == digest(candidate(raw, task, reply)))
            arm["proposed"] = changed
            if blocked:
                arm["state"] = trace["state"]
            elif item is None:
                arm["state"] = "missing"
            elif not changed:
                arm.update(state="unchanged", code=original)
            else:
                view = _view(item["suggested_answer"], explanations=expanded)
                _register(arm, view, row, codes, answers, alias, source is not None)
        # Both trials derive independently from the original. Neither can authorize a worker edit.
        trials = (("wording", wording, _wording_view), ("scope_trial", scope_trial, _scope_view))
        for name, enabled, project in trials:
            if not enabled:
                continue
            preview = previews.get(ticket)
            require(not blocked or preview is None)
            view = project(raw, preview) if preview else None
            arm = row["arms"][name] = {
                "code": None, "received": True, "request_reserved": False, "proposed": view is not None,
            }
            if blocked:
                arm["state"] = trace["state"]
            elif view is None:
                arm.update(state="unchanged", code=original)
            else:
                _register(arm, view, row, codes, answers, alias, True)
                require(arm["state"] == "changed")
    key = {"version": 2 if tool_evidence else 1, "questions": questions, "runs": rows}
    if wording:
        key["wording"] = {"version": 1, "explanations": True}
    if scope_trial:
        key["scope_trial"] = {"version": 1, "explanations": True}
    if source is not None:
        key["answers_digest"] = digest(answers)
    batch_id = digest(key)
    ids = list(_codes(rows))
    random.SystemRandom().shuffle(ids)
    out.mkdir(parents=True, exist_ok=False)
    write(out / "private.json", key)
    write(out / "grades.json", {"batch": batch_id, "grades": dict.fromkeys(ids)})
    write(out / "first-errors.json", {"batch": batch_id, "first_errors": dict.fromkeys(rows)})
    if source is not None:
        write(out / "reports.json", {"batch": batch_id, "answers": {k: answers[k] for k in ids}})
    return {"runs": len(rows), "questions": len(questions), "blind_ids": len(ids)}


def _labels(path, batch_id, field, allowed):
    if path is None:
        return {}
    data = read_response(path)
    require(set(data) == {"batch", field} and data["batch"] == batch_id)
    labels = data[field]
    require(isinstance(labels, dict) and labels.keys() <= allowed)
    return labels


def _label(row, label, extended):
    """Validate the independent judgment against available coordinates, never against candidates."""
    if label is None:
        return "unjudged"
    require(isinstance(label, dict))
    kind = label.get("kind")
    require(kind in ("tool", "decision", "report", "none"))
    if kind == "none":
        require(set(label) == {"kind"})
        return kind
    has_calls = "calls" in label
    require(not has_calls or (extended and kind == "tool"))
    require(set(label) == ({"kind", "turns", "calls"} if has_calls else {"kind", "turns"}))
    require(isinstance(label["turns"], list) and len(label["turns"]) == 2)
    lo, hi = label["turns"]
    require(type(lo) is type(hi) is type(row["turns"]) is int and 1 <= lo <= hi <= row["turns"])
    if kind == "tool":
        require(any(lo <= t <= hi for t in row["tool_turns"]))
    if has_calls:
        calls, turns = label["calls"], row["call_turns"]
        require(isinstance(calls, list) and calls)
        for call in calls:
            require(type(call) is int and 1 <= call <= len(turns))
            require(type(turns[call - 1]) is int and lo <= turns[call - 1] <= hi)
        require(len(calls) == len(set(calls)))
    return kind


def _calls(detail, counts):
    label = detail["label"]
    if not label or "calls" not in label:
        return
    counts["labeled"] += 1
    if detail["blocked"]:
        counts["blocked"] += 1
        return
    predicted = {item["call"] for item in detail["suspects"]}
    if not predicted:
        counts["missed"] += 1
        return
    expected = set(label["calls"])
    counts["compared"] += 1
    counts["tied"] += len(predicted) > 1
    detail["call_overlap"] = bool(predicted & expected)
    detail["call_exact"] = predicted == expected
    counts["overlap"] += detail["call_overlap"]
    counts["exact"] += detail["call_exact"]


def _location(rows, labels, *, extended=False, evidence=False):
    kinds, distances, details = Counter(), [], {}
    counts = dict.fromkeys(("labeled", "blocked", "missed", "compared", "overlap", "exact", "tied"), 0)
    false_flags = blocked_tools = 0
    for ticket, row in rows.items():
        label = labels.get(ticket)
        kind = _label(row, label, extended)
        kinds[kind] += 1
        blocked = row["state"] in ("abstain", "record_only")
        options = row["suspects"]
        if evidence:
            found = row["tool_evidence"]
            blocked = blocked or found["state"] != "ready"
            options = found["first"]
        detail = details[ticket] = {"label": label, "suspects": options, "distance": None}
        if extended:
            detail.update(blocked=blocked, call_overlap=None, call_exact=None)
            if evidence:
                detail["first_visible"] = found["first_visible"]
            _calls(detail, counts)
        if kind == "none":
            false_flags += bool(options)
        if kind == "tool":
            if blocked:
                blocked_tools += 1
            elif options:
                lo, hi = label["turns"]
                turn = options[0]["turn"]
                distance = max(0, lo - turn, turn - hi)
                distances.append(distance)
                detail["distance"] = distance
    result = {"labels": dict(kinds), "comparable": len(distances), "in_interval": distances.count(0),
              "blocked_tool": blocked_tools, "missed_tool": kinds["tool"] - len(distances) - blocked_tools,
              "mean_distance": mean(distances) if distances else None,
              "flags_on_none": false_flags, "runs": details}
    if extended:
        result["call_metrics"] = counts
    return result


def _compare_locations(previous, evidence):
    """Use the same independently labeled, eligible investigations. Count empty predictions as misses."""
    fields = ("both", "baseline_only", "evidence_only", "neither")
    counts = {key: dict.fromkeys(fields, 0) for key in ("in_interval", "call_overlap", "call_exact", "flags_on_none")}
    for ticket, left in previous.items():
        right = evidence[ticket]
        label = left["label"]
        if left["blocked"] or right["blocked"] or not label:
            continue
        if label["kind"] == "none":
            metrics = {"flags_on_none": (bool(left["suspects"]), bool(right["suspects"]))}
        elif label["kind"] == "tool":
            metrics = {"in_interval": (left["distance"] == 0, right["distance"] == 0)}
            if "calls" in label:
                for metric in ("call_overlap", "call_exact"):
                    metrics[metric] = (left[metric], right[metric])
        else:
            continue
        for metric, (a, b) in metrics.items():
            group = ("both" if b else "baseline_only") if a else ("evidence_only" if b else "neither")
            counts[metric][group] += 1
    return {k: {"eligible": sum(v.values()), **v} for k, v in counts.items()}


def _outcome(row, arm, grades):
    if arm["state"] not in ("changed", "unchanged"):
        return arm["state"]
    before, after = grades.get(row["original"]), grades.get(arm["code"])
    if before is None or after is None:
        return "unjudged"
    return {(False, True): "fixed", (True, False): "regressed",
            (True, True): "kept_pass", (False, False): "kept_fail"}[before, after]


def _count(rows, name):
    keys = ("proposed changed unchanged abstain record_only missing no_reply unjudged paired before_pass after_pass "
            "fixed regressed kept_pass kept_fail requests_reserved requests_unknown")
    counts = Counter(dict.fromkeys(keys.split(), 0))
    for row in rows:
        arm = row["arms"][name]
        counts[arm["state"]] += 1
        counts["proposed"] += arm["proposed"]
        counts["no_reply"] += not arm["received"]
        counts["requests_reserved"] += arm["request_reserved"] is True
        counts["requests_unknown"] += arm["request_reserved"] is None
        if arm["state"] not in ("changed", "unchanged"):
            continue
        outcome = arm["outcome"]
        counts[outcome] += 1
        if outcome == "unjudged":
            continue
        counts["paired"] += 1
        counts["before_pass"] += outcome in ("regressed", "kept_pass")
        counts["after_pass"] += outcome in ("fixed", "kept_pass")
    return {"runs": len(rows), **counts}


def _verify_answers(folder, key, batch_id, marks):
    """Require the same question, answer ID and displayed text, even for an original with no edits."""
    if not any(value is not None for value in marks.values()):
        return "no_grades"
    if "answers_digest" not in key:
        return "unbound"  # Historical or source-free sheet. Do not claim a check we could not make.
    reports = read_response(folder / "reports.json")
    require(set(reports) == {"batch", "answers"} and reports["batch"] == batch_id)
    answers = reports["answers"]
    require(isinstance(answers, dict) and answers.keys() == _codes(key["runs"]))
    require(digest(answers) == key["answers_digest"])
    return "verified"


_PAIRED = {"fixed", "regressed", "kept_pass", "kept_fail"}


def _head_to_head(rows, left, right):
    """Contrast decisions only on runs with three judgments (shared IDs need just one mark)."""
    coverage = dict.fromkeys(("both", "left_only", "right_only", "neither"), 0)
    by_original = {key: coverage.copy() for key in ("passed", "failed")}

    def bucket(a, b):
        return ("both" if b else "left_only") if a else ("right_only" if b else "neither")

    for row in rows.values():
        a, b = (row["arms"][name]["outcome"] for name in (left, right))
        pair = bucket(a in _PAIRED, b in _PAIRED)
        coverage[pair] += 1
        if pair == "both":
            group = "passed" if a in ("regressed", "kept_pass") else "failed"
            passed = ("fixed", "kept_pass")
            by_original[group][bucket(a in passed, b in passed)] += 1
    return {"left": left, "right": right, "paired": coverage, "after_pass": by_original}


def _matched(rows, names):
    common = [row for row in rows.values() if all(a["outcome"] in _PAIRED for a in row["arms"].values())]
    return {
        "runs": len(rows),
        "common": {"paired": len(common), "arms": {name: _count(common, name) for name in names}},
        "comparisons": [_head_to_head(rows, a, b) for a, b in combinations(names, 2)],
    }


def _distinct_pair(rows, left, right):
    """Display identity is local to a ticket. A shared revision isn't a competing answer."""
    counts = dict.fromkeys(("same_original", "same_revision", "unavailable"), 0)
    groups = {k: {} for k in ("different", "left_changed", "right_changed", "both_changed")}
    for ticket, row in rows.items():
        a, b = (row["arms"][name]["code"] for name in (left, right))
        if a is None or b is None:
            counts["unavailable"] += 1
        elif a == b:
            counts["same_original" if a == row["original"] else "same_revision"] += 1
        else:
            groups["different"][ticket] = row
            if a == row["original"]:
                side = "right_changed"
            elif b == row["original"]:
                side = "left_changed"
            else:
                side = "both_changed"
            groups[side][ticket] = row

    comparison = {"left": left, "right": right, **counts}
    for key, subset in groups.items():
        result = _head_to_head(subset, left, right)
        comparison[key] = {"runs": len(subset), "paired": result["paired"], "after_pass": result["after_pass"]}
    return comparison


def _distinct(rows, names):
    """Show outcomes conditional on a visible edit, separately from the whole-batch estimates."""
    changed = {}
    for name in names:
        edited = [r for r in rows.values() if r["arms"][name]["state"] == "changed"]
        changed[name] = _count(edited, name)
    return {
        "runs": len(rows),
        "changed": changed,
        "comparisons": [_distinct_pair(rows, a, b) for a, b in combinations(names, 2)],
    }


def score(folder, grades, out, *, first_errors=None):
    key = read_response(folder / "private.json")
    require(type(key["version"]) is int and key["version"] in (1, 2))
    extended = key["version"] == 2
    rows, batch_id = key["runs"], digest(key)
    marks = _labels(grades, batch_id, "grades", _codes(rows))
    require(all(v is None or type(v) is bool for v in marks.values()))
    report_check = _verify_answers(folder, key, batch_id, marks)
    labels = _labels(first_errors, batch_id, "first_errors", set(rows))
    location = _location(rows, labels, extended=extended)
    if extended:
        evidence = _location(rows, labels, extended=True, evidence=True)
        comparison = _compare_locations(location["runs"], evidence["runs"])
    for row in rows.values():
        for arm in row["arms"].values():
            arm["outcome"] = _outcome(row, arm, marks)
    names = list(next(iter(rows.values()))["arms"])
    by_question = {}
    for question in sorted(key["questions"]):
        group = [r for r in rows.values() if r["question"] == question]
        by_question[question] = {n: _count(group, n) for n in names}
    complete = [q for q, group in by_question.items() if all(c["paired"] == c["runs"] for c in group.values())]
    totals = {}
    for name in names:
        stats = totals[name] = _count(rows.values(), name)
        full = [by_question[q][name] for q in complete]
        for side in ("before", "after"):
            rates = [s[side + "_pass"] / s["paired"] for s in full]
            stats[side + "_question_mean"] = mean(rates) if rates else None
            stats[side + "_all_correct"] = rates.count(1) if rates else None
    summary = {"batch": batch_id, "runs": len(rows), "questions": len(by_question), "complete_questions": complete,
               "arms": totals, "by_question": by_question, "report_check": report_check}
    matched = _matched(rows, names)
    distinct = _distinct(rows, names) if "answers_digest" in key else None
    out.mkdir(parents=True, exist_ok=False)
    write(out / "summary.json", summary)
    write(out / "matched.json", {"batch": batch_id, "report_check": report_check, **matched})
    if distinct is not None:
        write(out / "distinct.json", {"batch": batch_id, "report_check": report_check, **distinct})
    write(out / "pairs.json", {k: {"source": r["source"], "arms": r["arms"]} for k, r in rows.items()})
    write(out / "localization.json", location)
    if extended:
        write(out / "tool-localization.json", evidence)
        write(out / "localization-comparison.json", comparison)
    return summary


def _named(items):
    result = {}
    for item in items:
        name, sep, path = item.partition("=")
        require(sep and path and name not in result)
        result[name] = Path(path)
    return result


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    subs = cli.add_subparsers(dest="command", required=True)
    prep = subs.add_parser("prepare")
    prep.add_argument("batch", type=Path)
    prep.add_argument("--source", type=Path)
    prep.add_argument("--tool-evidence", action="store_true",
                      help="also compare supported tool errors and optional call labels (requires --source)")
    prep.add_argument("--wording", action="store_true",
                      help="compare revalidated local wording and include explanations in all reports")
    prep.add_argument("--scope-trial", action="store_true",
                      help="compare an unresolved observation with a reported secondary cause (requires --source)")
    prep.add_argument("--sample-dir", type=Path, help="original monitor samples for --wording or --scope-trial")
    prep.add_argument("--reconciled", action="append", default=[], metavar="ARM=DIR")
    prep.add_argument("--receipts", action="append", default=[], metavar="ARM=DIR")
    grade = subs.add_parser("score")
    grade.add_argument("folder", type=Path)
    grade.add_argument("--grades", type=Path, required=True)
    grade.add_argument("--first-errors", type=Path)
    for parser in (prep, grade):
        parser.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        if args.command == "prepare":
            result = prepare(args.batch, args.out, reconciled=_named(args.reconciled),
                             receipts=_named(args.receipts), source=args.source, tool_evidence=args.tool_evidence,
                             wording=args.wording, scope_trial=args.scope_trial, sample_dir=args.sample_dir)
        else:
            result = score(args.folder, args.grades, args.out, first_errors=args.first_errors)
            result.pop("by_question")
    except (ValueError, TypeError, OSError, KeyError, IndexError, RecursionError, OverflowError, AttributeError) as exc:
        cli.exit(2, f"Paired evaluation failed ({type(exc).__name__}). Check batch, labels and output path.\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
