"""Summarize one grader's file, or compare two graders on the same blind packet.

    python scripts/compare_grades.py results/grading/v4-pilot/grades_opus.json
    python scripts/compare_grades.py results/grading/v4-pilot/grades_opus.json results/grading/v4-pilot/grades_gemini.json

Each grades file is {"runs": [...]} or a bare list, with its own adjacent blind_key.json.
Read the published batch indices and registered plans. Answer digests are compared between keys,
never by following answer_file. For usage-bound keys also verify all dispatch receipts.
Final-run counters still omit superseded attempts.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from triage import (
    grading_feedback,
    grading_observation,
    grading_usage,
    holmes_io,
    v4_inputs,
)
from triage.grading import (
    cause_credit,
    cause_fate,
    check_packet,
    coverage_config,
    digest,
    pass_bounds,
    plan_digest,
    question,
    validate_causes,
)


def _payload(path, fingerprints):
    """Optionally bind a single batch comparison to the exact bytes it parses."""
    payload = holmes_io.read_payload(path)
    if fingerprints is not None:
        if path.name in fingerprints:
            raise ValueError("ambiguous input name in fingerprint set")
        fingerprints[path.name] = sha256(payload).hexdigest()
    return payload


def _read(path, *, fingerprints=None):
    # Reuse the CLI parser's duplicate-key and non-standard number checks for
    # both supported formats. Do not let a bare list introduce sibling fields.
    raw = (
        path.read_text(encoding="utf-8-sig")
        if fingerprints is None
        else _payload(path, fingerprints).decode("utf-8-sig")
    )
    if raw.lstrip().startswith("["):
        data = holmes_io.parse_object('{"runs":' + raw + "}")
        if set(data) != {"runs"}:
            raise ValueError("invalid grades array")
        return data["runs"]
    return holmes_io.parse_object(raw)


def _answer_matches(row, tag, sid, repeat):
    name = row.get("answer_file")
    return (
        isinstance(name, str)
        and name.replace("\\", "/") == f"results/holmes_batch/{tag}/{sid}-r{repeat}.json"
    )


def _valid_tag(tag):
    return isinstance(tag, str) and re.fullmatch(r"[\w-][\w.+-]*", tag) and not tag.endswith(".")


def _normalize_key(key):
    """Normalize the already checked run/cause IDs and verify one identity per answer."""
    normalized, tags, jobs = {}, {}, set()
    for code, link in key.items():
        sid = question(code)
        tag, rep = link.get("tag"), link.get("repeat")
        if not _valid_tag(tag) or tags.setdefault(tag.casefold(), tag) != tag:
            raise ValueError("invalid or aliased batch tag")
        if (
            type(rep) is not int
            or rep < 1
            or "cluster" not in link
            or not isinstance(link["cluster"], (str, type(None)))
            or not _answer_matches(link, tag, sid, rep)
        ):
            raise ValueError("invalid batch identity or answer path")
        job = (tag, sid.casefold(), rep)
        if job in jobs:
            raise ValueError("duplicate batch run")
        jobs.add(job)
        item = dict(link, answer_file=link["answer_file"].replace("\\", "/"))
        if "answer_sha256" in item:
            answer_hash = item["answer_sha256"]
            if not isinstance(answer_hash, str) or not re.fullmatch("[0-9a-fA-F]{64}", answer_hash):
                raise ValueError("invalid answer digest")
            item["answer_sha256"] = answer_hash.lower()
        if "cause_ids" in item:
            item["cause_ids"] = sorted(item["cause_ids"])
        normalized[code] = item
    if len({"cause_ids" in k for k in normalized.values()}) != 1:
        raise ValueError("incomplete cause manifest")
    return normalized


def _labels(row, link):
    sid = question(row["run"])
    identity = {
        "id": f"{link['tag']} {sid} r{link['repeat']}",
        "scenario": sid,
        "tag": link["tag"],
        "repeat": link["repeat"],
        "cluster": link["cluster"],
    }
    for field, value in identity.items():
        if field in row and (row[field] != value or type(row[field]) is not type(value)):
            raise ValueError("grade identity contradicts blind key")
    if "answer_file" in row and not _answer_matches(row, link["tag"], sid, link["repeat"]):
        raise ValueError("grade answer path contradicts blind key")
    if any(type(row.get(k)) is not bool for k in ("json_ok", "pass", "strict_pass")):
        raise ValueError("expected boolean grade flags")
    extra = row.get("extra")
    if (
        not isinstance(extra, list)
        or type(row.get("extra_count")) is not int
        or len(extra) != row["extra_count"]
    ):
        raise ValueError("invalid extra count")
    for e in extra:
        if (
            not isinstance(e, dict)
            or not isinstance(e.get("object"), str)
            or not e["object"].strip()
            or e.get("kind")
            not in ("无害改动", "sidecar 所在的服务", "后台服务", "被拖累的上游", "不存在的问题")
        ):
            raise ValueError("invalid extra label")
    strict = not extra
    for c in row["causes"]:
        cause_fate(c)
        strict = strict and c["location"] == c["mechanism"] == "对"
    minimum, maximum = pass_bounds(row, link)
    negative = "部分" if any(c["location"] == "对" for c in row["causes"]) else "错"
    if (
        row["pass"] not in (minimum, maximum)
        or row.get("verdict") != ("通过" if row["pass"] else negative)
        or row["strict_pass"] != strict
    ):
        raise ValueError("inconsistent verdict or pass flags")


def _check_repeats(rows, key):
    """No legacy flag assignment may make the same cause both required and optional.

    An uncertain pass needs *every* involved mechanism to be optional. An
    uncertain failure needs at least one of its mechanisms to be required.
    Do not infer actual flags or use any assignment for scoring.
    """
    optional, failures = set(), []
    for row in rows:
        link = key[row["run"]]
        low, high = pass_bounds(row, link)
        if low == high:
            continue
        unknown = {c["cause"] for c in row["causes"] if cause_credit(c, link) is None}
        if row["pass"]:
            optional.update(unknown)
        else:
            failures.append(unknown)
    if any(ids <= optional for ids in failures):
        raise ValueError("inconsistent decidability across repeated grades")


def _single_group(key):
    if len(grading_feedback.groups(key)) > 1:
        raise ValueError("separate feedback groups before summarizing")


def score_bounds(grades, key):
    """Aggregate only frozen labels. Vary missing reference flags, never the assigned labels.

    All extreme counts are attainable together because requiring a definite
    mechanism is monotone. These are sensitivity bounds, not corrected grades.
    """
    _single_group(key)
    rows = list(grades.values())
    limits = [pass_bounds(g, key[g["run"]]) for g in rows]
    causes = [(c, key[g["run"]]) for g in rows for c in g["causes"]]
    located = [(c, link) for c, link in causes if c["location"] == "对"]
    credit = [cause_credit(c, link) for c, link in located]
    uncertain = [r for r in rows if any(c["mechanism"] == "如实未定" for c in r["causes"])]
    return {
        "runs": len(rows),
        "recorded_pass": sum(g["pass"] for g in rows),
        "strict_pass": sum(g["strict_pass"] for g in rows),
        "pass_min": sum(low for low, _ in limits),
        "pass_max": sum(high for _, high in limits),
        "partial": sum(g["verdict"] == "部分" for g in rows),
        "wrong": sum(g["verdict"] == "错" for g in rows),
        "runs_with_honest_uncertainty": len(uncertain),
        "among_them_with_extras": sum(bool(g["extra"]) for g in uncertain),
        "causes": len(causes),
        "locations_correct": len(located),
        "mechanism_min_at_correct_locations": sum(c is True for c in credit),
        "mechanism_max_at_correct_locations": sum(c is not False for c in credit),
        "reference_flags_present": all("cause_decidable" in link for link in key.values()),
        "cause_manifest_present": all("cause_ids" in link for link in key.values()),
        "receipt_present": all("packet_id" in link for link in key.values()),
        "plan_known": all(link.get("plan_known") is True for link in key.values()),
    }


def load(path, *, fingerprints=None):
    path = Path(path)
    data = _read(path, fingerprints=fingerprints)
    rows = data.get("runs") if isinstance(data, dict) else data
    key = holmes_io.parse_object(_payload(path.parent / "blind_key.json", fingerprints))
    validate_causes(rows, key)
    check_packet(data, key)
    key = _normalize_key(key)
    for row in rows:
        _labels(row, key[row["run"]])
    _check_repeats(rows, key)
    return {row["run"]: row for row in rows}, key


class CheckedBatch(NamedTuple):
    config: dict | None
    rows: dict
    tokens: dict
    attempts: dict | None


def tokens(key):
    """One record per published run, including runs with unknown usage."""
    return {code: total for batch in checked_batches(key).values() for code, total in batch.tokens.items()}


def checked_batches(key, *, fingerprints=None):
    """Keep plans and index rows from the very reads checked against the private key."""
    by_tag = defaultdict(dict)
    for code, link in key.items():
        by_tag[link["tag"]][question(code), link["repeat"]] = code
    bound_observation = any("observation_sha256" in link for link in key.values())
    bound_usage = any("usage_sha256" in link for link in key.values())
    out = {}
    for tag, by_job in by_tag.items():
        expected = by_job.copy()
        if not _valid_tag(tag):
            raise ValueError("invalid index tag")
        path = REPO / "results" / "holmes_batch" / tag / "runs.jsonl"
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("linked batch index")
        index, totals = {}, {}
        for line in _payload(path, fingerprints).splitlines():
            if not line.strip():
                continue
            row = holmes_io.parse_object(line)
            sid, rep = row.get("scenario"), row.get("repeat")
            if not isinstance(sid, str) or type(rep) is not int or (sid, rep) not in expected:
                raise ValueError("duplicate or ungraded batch run")
            code = expected.pop((sid, rep))
            index[code] = row
            if "index_sha256" in key[code] and key[code]["index_sha256"] != digest(row):
                raise ValueError("batch index changed after grading packet was created")
            if "answer_sha256" in row and (
                not isinstance(row["answer_sha256"], str)
                or not re.fullmatch("[a-f0-9]{64}", row["answer_sha256"])
                or row["answer_sha256"] != key[code].get("answer_sha256")
            ):
                raise ValueError("answer digest differs from grading key")
            if (
                row.get("tag", tag) != tag
                or row.get("cluster") != key[code]["cluster"]
                or not _answer_matches(row, tag, sid, rep)
            ):
                raise ValueError("misattributed batch run")
            if (
                "exit" not in row
                or holmes_io.outcome_problem(row)
                or row.get("record_only")
                or row.get("report_status") in ("missing", "reported_error", "incomplete_answer")
            ):
                raise ValueError("failed or unfinished batch run")
            grading_feedback.check_link(row, key[code])
            v4_inputs.check_link(row, key[code])
            total = row.get("total_tokens")
            if (
                total is not None
                and not holmes_io.valid_counter(total)
                or type(row.get("usage_incomplete", False)) is not bool
            ):
                raise ValueError("invalid batch usage")
            totals[code] = None if row.get("usage_incomplete") else total
        if expected:
            raise ValueError("missing batch run")
        config = coverage_config(path.parent, list(index.values()))
        fingerprint = plan_digest(config) if config is not None else None
        for code in by_job.values():
            link = key[code]
            if config is None and link.get("plan_known") is True:
                raise ValueError("registered repeat target unavailable")
            if "plan_sha256" in link and link["plan_sha256"] != fingerprint:
                raise ValueError("batch plan changed after grading packet was created")
            if bound_observation and (
                config is None
                or grading_observation.fingerprint(index[code], config["plan"]) != link.get("observation_sha256")
            ):
                raise ValueError("observation differs from the grading packet")
        attempts = None
        if bound_usage:
            snapshots = grading_usage.snapshot(path.parent, list(index.values()), config)
            attempts = {code: snapshots[job] for job, code in by_job.items()}
            for code, record in attempts.items():
                if record["usage_sha256"] != key[code].get("usage_sha256"):
                    raise ValueError("dispatch usage changed since the grading packet was created")
        out[tag] = CheckedBatch(config, index, totals, attempts)
    return out


def summary(grades, tok, key):
    coverage = score_bounds(grades, key)
    passed = sum(g["pass"] for g in grades.values())
    by_sc = defaultdict(list)
    for c, g in grades.items():
        by_sc[question(c)].append(g["pass"])
    allright = sorted(s for s, v in by_sc.items() if all(v))
    verdicts = {v: sum(g["verdict"] == v for g in grades.values()) for v in ("通过", "部分", "错")}
    total = None if None in tok.values() else sum(tok.values())
    per_pass = "n/a (zero passes)"
    if passed:
        per_pass = "unknown" if total is None else f"{total / passed:.2f}"
    print(
        f"runs {len(grades)}  pass {passed} ({passed / len(grades):.1%})  "
        f"strict {sum(g['strict_pass'] for g in grades.values())}  verdicts {verdicts}"
    )
    print(
        f"all-correct scenarios {len(allright)}/{len(by_sc)} {allright}  "
        f"tokens per pass {per_pass} (total {total if total is not None else 'unknown'})"
    )
    for sid in sorted(by_sc):
        print(f"  {sid}: {sum(by_sc[sid])}/{len(by_sc[sid])}")
    loc, mech, kinds = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0, 0]), defaultdict(int)
    by_requirement = defaultdict(lambda: defaultdict(int))
    for code, g in grades.items():
        link = key[code]
        for c in g["causes"]:
            loc[c["cause"]][0] += c["location"] == "对"
            loc[c["cause"]][1] += 1
            if c["location"] == "对":
                credit = cause_credit(c, link)
                mech[c["cause"]][0] += credit is True
                mech[c["cause"]][1] += credit is not False
                mech[c["cause"]][2] += 1
                flag = link.get("cause_decidable", {}).get(c["cause"])
                group = {True: "true", False: "false", None: "unknown"}[flag]
                by_requirement[group][c["mechanism"]] += 1
        for e in g["extra"]:
            kinds[e["kind"]] += 1

    def bounds(numbers):
        low, high, total = numbers
        return f"{low}/{total}" if low == high else f"{low}..{high}/{total}"

    print(
        "  per cause  location / mechanism(given location):",
        {k: f"{v[0]}/{v[1]} {bounds(mech[k])}" for k, v in sorted(loc.items())},
    )
    print(
        "  mechanism labels at correct locations by decidability:",
        {k: dict(sorted(v.items())) for k, v in sorted(by_requirement.items())},
    )
    if coverage["pass_min"] != coverage["pass_max"]:
        print(
            f"  Pass range without decidability: {coverage['pass_min']}..{coverage['pass_max']}. "
            "Reported rates and token ratios use recorded labels."
        )
    print(
        "  extra by kind:",
        dict(kinds),
        " runs with extra:",
        sum(g["extra_count"] > 0 for g in grades.values()),
    )


def compare(a, b, *, key=None):
    """Build the report before printing either grader's result."""
    if a.keys() != b.keys():
        raise ValueError("different graded runs")
    # A grader-specific assignment to a missing legacy reference flag could
    # make each input valid on its own, but not both in the same blind packet.
    shared = key if key is not None else {code: {} for code in a}
    _single_group(shared)
    try:
        _check_repeats([*a.values(), *b.values()], shared)
    except ValueError as exc:
        raise ValueError("inconsistent decidability across graders for the same blind key") from exc
    diffs = []
    cells = same = 0
    for code in sorted(a):
        left, right = a[code], b[code]
        for field in ("verdict", "pass", "strict_pass", "json_ok", "extra_count"):
            if left[field] != right[field]:
                diffs.append(f"{code} {field}: {left[field]} vs {right[field]}")
        if sorted((e["object"], e["kind"]) for e in left["extra"]) != sorted(
            (e["object"], e["kind"]) for e in right["extra"]
        ):
            diffs.append(f"{code} extra objects or labels differ")
        ac = {c["cause"]: c for c in left["causes"]}
        bc = {c["cause"]: c for c in right["causes"]}
        if ac.keys() != bc.keys():
            raise ValueError("different cause sets across graders")
        for cid in sorted(ac):
            for field in ("location", "mechanism", "fate"):
                x, y = ac[cid][field], bc[cid][field]
                # Retain the historical two-cell metric. Report fate separately.
                if field != "fate":
                    cells += 1
                    same += x == y
                if x != y:
                    diffs.append(f"{code} {cid} {field}: {x} vs {y}")
    agree_v = sum(a[c]["verdict"] == b[c]["verdict"] for c in a)
    agree_p = sum(a[c]["pass"] == b[c]["pass"] for c in a)
    counts = (
        f"verdict agree {agree_v}/{len(a)}  pass agree {agree_p}/{len(a)}  "
        f"cause cells agree {same}/{cells} (location and mechanism)"
    )
    return [f"common runs {len(a)}", counts, *diffs]


def _subset(items, group):
    return {code: items[code] for code in group}


def _bounds(grades, groups):
    if groups.keys() == {grading_feedback.NONE}:
        return score_bounds(grades, groups[grading_feedback.NONE])
    return {
        "feedback_groups": {
            mode: {**grading_feedback.exposure(group), **score_bounds(_subset(grades, group), group)}
            for mode, group in groups.items()
        }
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check and summarize one or two complete V4 grade files.")
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path, nargs="?")
    reports = parser.add_mutually_exclusive_group()
    reports.add_argument(
        "--usage-only", action="store_true",
        help="Summarize registered dispatches from one packet created with --bind-usage.",
    )
    reports.add_argument(
        "--bounds-only", action="store_true",
        help="Report aggregate pass and mechanism bounds for one grader as JSON, without identities or tokens.",
    )
    args = parser.parse_args(argv)
    if args.usage_only and args.second:
        parser.error("usage requires one grade file at a time")
    if args.bounds_only and args.second:
        parser.error("bounds require one grade file at a time")
    try:
        a, key = load(args.first)
        groups = grading_feedback.groups(key)
        if args.usage_only:
            report = grading_usage.report(a, groups, checked_batches(key))
            print(json.dumps(report, sort_keys=True, allow_nan=False))
            return
        if args.second:
            b, other = load(args.second)
            if key != other:
                raise ValueError("different blind keys")
            if len(groups) > 1:
                # A split must not conceal incompatible grades for the same cause.
                _check_repeats([*a.values(), *b.values()], key)
            agreement = {
                mode: compare(_subset(a, group), _subset(b, group), key=group)
                for mode, group in groups.items()
            }
        tok = tokens(key)
    except (OSError, RecursionError, UnicodeError, json.JSONDecodeError):
        parser.error("missing, unreadable or malformed grade file, blind key or batch index")
    except ValueError as exc:
        parser.error(str(exc))

    if args.bounds_only:
        print(json.dumps(_bounds(a, groups), sort_keys=True))
        return

    if not all("packet_id" in k for k in key.values()):
        print("Legacy grades without packet identifiers. Cannot detect a grade file copied between packets.")
    if not all("cause_ids" in k for k in key.values()):
        print("Legacy key without cause_ids. Consistently omitted trailing causes cannot be detected.")
    if not all("cause_decidable" in k for k in key.values()):
        print("Legacy key without cause_decidable. Uncertain mechanism credit is reported as a range.")
    if not all(k.get("plan_known") is True for k in key.values()):
        print("Historical coverage only. Cannot verify every original repeat target.")
    hashed = sum("answer_sha256" in link for link in key.values())
    print(
        f"Answer hashes in {hashed}/{len(key)} keys. Compared between packets only. Answer files are not reopened."
    )
    print("Usage covers final runs.jsonl records only. Earlier attempts and retries are excluded.")
    for mode, group in sorted(groups.items()):
        if mode != grading_feedback.NONE or len(groups) > 1:
            print(f"== feedback group {mode}")
            if counts := grading_feedback.exposure(group):
                print(f"Verified hints {counts['verified_hints']} across {counts['runs_with_hints']}/{len(group)} runs.")
        usage = _subset(tok, group)
        print(f"== {args.first.name}")
        summary(_subset(a, group), usage, group)
        if args.second:
            print(f"== {args.second.name}")
            summary(_subset(b, group), usage, group)
            print("== agreement")
            print("\n".join(agreement[mode]))


if __name__ == "__main__":
    main()
