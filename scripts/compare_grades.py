"""Summarize one grader's file, or compare two graders on the same blind packet.

    python scripts/compare_grades.py results/grading/v4-pilot/grades_opus.json
    python scripts/compare_grades.py results/grading/v4-pilot/grades_opus.json results/grading/v4-pilot/grades_gemini.json

Each grades file is {"runs": [...]} or a bare list, with its own adjacent blind_key.json.
Only the published batch indices are read. Answer digests are compared between keys,
never by following answer_file. The indices omit earlier attempts and retries.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from triage import holmes_io
from triage.grading import check_coverage, check_packet, digest, question, validate_causes


def _read(path):
    # Reuse the CLI parser's duplicate-key and non-standard number checks for
    # both supported formats. Do not let a bare list introduce sibling fields.
    raw = path.read_text(encoding="utf-8-sig")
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
    passed = strict = not extra
    for c in row["causes"]:
        loc, mech = c.get("location"), c.get("mechanism")
        if (
            loc not in ("对", "没定", "错")
            or mech not in ("对", "如实未定", "没定", "错", "-")
            or (loc == "错") != (mech == "-")
            or c.get("fate") not in ("找到", "机制没定", "位置没定", "漏掉", "判给别处")
        ):
            raise ValueError("invalid cause label")
        passed = passed and loc == "对" and mech in ("对", "如实未定")
        strict = strict and loc == mech == "对"
    if (
        row.get("verdict") not in ("通过", "部分", "错")
        or (row["verdict"] == "通过") != passed
        or row["pass"] != passed
        or row["strict_pass"] != strict
    ):
        raise ValueError("inconsistent verdict or pass flags")


def load(path):
    path = Path(path)
    data = _read(path)
    rows = data.get("runs") if isinstance(data, dict) else data
    key = holmes_io.read_response(path.parent / "blind_key.json")
    validate_causes(rows, key)
    check_packet(data, key)
    key = _normalize_key(key)
    for row in rows:
        _labels(row, key[row["run"]])
    return {row["run"]: row for row in rows}, key


def tokens(key):
    """One record per published run, including runs with unknown usage."""
    by_tag = defaultdict(dict)
    for code, link in key.items():
        by_tag[link["tag"]][question(code), link["repeat"]] = code
    out = {}
    for tag, expected in by_tag.items():
        if not _valid_tag(tag):
            raise ValueError("invalid index tag")
        path = REPO / "results" / "holmes_batch" / tag / "runs.jsonl"
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("linked batch index")
        rows = []
        for line in path.read_bytes().splitlines():
            if not line.strip():
                continue
            row = holmes_io.parse_object(line)
            sid, rep = row.get("scenario"), row.get("repeat")
            if not isinstance(sid, str) or type(rep) is not int or (sid, rep) not in expected:
                raise ValueError("duplicate or ungraded batch run")
            code = expected.pop((sid, rep))
            rows.append(row)
            if "index_sha256" in key[code] and key[code]["index_sha256"] != digest(row):
                raise ValueError("batch index changed after grading packet was created")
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
            total = row.get("total_tokens")
            if (
                total is not None
                and not holmes_io.valid_counter(total)
                or type(row.get("usage_incomplete", False)) is not bool
            ):
                raise ValueError("invalid batch usage")
            out[code] = None if row.get("usage_incomplete") else total
        if expected:
            raise ValueError("missing batch run")
        known = check_coverage(path.parent, rows)
        if not known and any(k.get("plan_known") is True and k["tag"] == tag for k in key.values()):
            raise ValueError("registered repeat target unavailable")
    return out


def summary(grades, tok):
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
    loc, mech, kinds = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0]), defaultdict(int)
    for g in grades.values():
        for c in g["causes"]:
            loc[c["cause"]][0] += c["location"] == "对"
            loc[c["cause"]][1] += 1
            if c["location"] == "对":
                mech[c["cause"]][0] += c["mechanism"] in ("对", "如实未定")
                mech[c["cause"]][1] += 1
        for e in g["extra"]:
            kinds[e["kind"]] += 1
    print(
        "  per cause  location / mechanism(given location):",
        {k: f"{v[0]}/{v[1]} {mech[k][0]}/{mech[k][1]}" for k, v in sorted(loc.items())},
    )
    print(
        "  extra by kind:",
        dict(kinds),
        " runs with extra:",
        sum(g["extra_count"] > 0 for g in grades.values()),
    )


def compare(a, b):
    """Build the report before printing either grader's result."""
    if a.keys() != b.keys():
        raise ValueError("different graded runs")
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


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check and summarize one or two complete V4 grade files.")
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path, nargs="?")
    args = parser.parse_args(argv)
    try:
        a, key = load(args.first)
        if args.second:
            b, other = load(args.second)
            if key != other:
                raise ValueError("different blind keys")
            agreement = compare(a, b)
        tok = tokens(key)
    except (OSError, RecursionError, UnicodeError, json.JSONDecodeError):
        parser.error("missing, unreadable or malformed grade file, blind key or batch index")
    except ValueError as exc:
        parser.error(str(exc))

    if not all("packet_id" in k for k in key.values()):
        print("Legacy grades without packet identifiers. Cannot detect a grade file copied between packets.")
    if not all("cause_ids" in k for k in key.values()):
        print("Legacy key without cause_ids. Consistently omitted trailing causes cannot be detected.")
    if not all(k.get("plan_known") is True for k in key.values()):
        print("Historical coverage only. Cannot verify every original repeat target.")
    hashed = sum("answer_sha256" in link for link in key.values())
    print(
        f"Answer hashes in {hashed}/{len(key)} keys. Compared between packets only. Answer files are not reopened."
    )
    print("Usage covers final runs.jsonl records only. Earlier attempts and retries are excluded.")
    print(f"== {args.first.name}")
    summary(a, tok)
    if args.second:
        print(f"== {args.second.name}")
        summary(b, tok)
        print("== agreement")
        print("\n".join(agreement))


if __name__ == "__main__":
    main()
