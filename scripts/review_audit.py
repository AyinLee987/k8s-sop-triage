"""Local evaluator only. Count FL review flags against frozen labels without changing grades."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.trajectory_cost import DEFAULT, FILES, sources
from triage.grading import cause_fate, validate_causes
from triage.holmes_io import read_response
from triage.log_window import GUIDE as WINDOW_GUIDE
from triage.log_window import audit
from triage.reviewer import GUIDE
from triage.trajectory import review

GRADES = DEFAULT.parents[1] / "grading" / "v4-learn"


def match(grades, key, files=FILES):
    """Check both historical identifiers. No fuzzy joins or partial coverage."""
    validate_causes(grades, key)
    matched = {}
    if len(grades) != len(files) or len(key) != len(files):
        raise ValueError("incomplete FL grades")
    for row in grades:
        link = key[row["run"]]
        question = row["run"].split("-")[0]
        name = f"{question}-r{link['repeat']}.json"
        if (
            name not in files
            or name in matched
            or type(link["repeat"]) is not int
            or link["tag"] != DEFAULT.name
            or row["id"] != f"{DEFAULT.name} {question} r{link['repeat']}"
            or link["answer_file"].replace("\\", "/") != f"results/holmes_batch/{DEFAULT.name}/{name}"
        ):
            raise ValueError("ambiguous grade mapping")
        if (
            type(row["pass"]) is not bool
            or type(row["json_ok"]) is not bool
            or not isinstance(row["extra"], list)
            or type(row["extra_count"]) is not int
            or len(row["extra"]) != row["extra_count"]
        ):
            raise ValueError("invalid FL annotation")
        ordered = sorted(row["causes"], key=lambda item: int(item["cause"].rsplit("#", 1)[1]))
        fates = [cause_fate(c, allow_fate_only=True) for c in ordered]
        matched[name] = {
            "passed": row["pass"],
            "extra": bool(row["extra"]),
            "valid": row["json_ok"],
            "fates": fates,
        }
    return matched


def collect():
    # Screen first. Neither detector receives a grade, case ID, or answer key.
    traces = {}
    for path in sources(DEFAULT):
        raw = read_response(path)
        result, windows = review(raw), audit(raw)
        if windows["state"] != "ok":
            raise ValueError("window audit incomplete")
        traces[path.name] = {
            "state": result["state"],
            "checks": {f["code"] for f in result["findings"] + windows["findings"]},
            "editable": result["state"] == "review"
            and any(f["action"] in ("qualify", "reopen") for f in result["findings"]),
        }
    labels = match(
        read_response(GRADES / "grades_final.json")["runs"], read_response(GRADES / "blind_key.json")
    )
    return [{**traces[name], **labels[name], "name": name[:-5]} for name in FILES]


def questions(rows):
    return len({r["name"].split("-")[0] for r in rows})


def report(rows):
    failed = [r for r in rows if not r["passed"]]
    extra = [r for r in failed if r["extra"]]
    covered = [r for r in extra if set(r["fates"]) == {"找到"}]
    valid = [r for r in covered if r["valid"]]
    causes = Counter(f for r in rows for f in r["fates"])
    lines = [
        "# 哪些错误值得优先复核",
        "",
        f"沿用原判分。{questions(rows)} 题共 {len(rows)} 次调查，{len(rows) - len(failed)} 次通过。"
        f"按根因条目算，{sum(causes.values())} 项中找到 {causes['找到']} 项，位置未定 {causes['位置没定']} 项，"
        f"机制未定 {causes['机制没定']} 项，漏掉 {causes['漏掉']} 项"
        + (f"，判给别处 {causes['判给别处']} 项。" if causes["判给别处"] else "。"),
        "",
        (
            f"未通过的 {len(failed)} 次里，{len(extra)} 次多报。"
            f"其中 {len(covered)} 次已找到全部目标，{len(valid)} 次还具备可解析的原报告。"
            "这些是值得核对的记录。未改写报告，不能把它们计作改对。"
        ),
        "",
        "| 未通过记录 | 逐项原判 | 有多报 | 原报告可解析 |",
        "| --- | --- | --- | --- |",
    ]
    yn = {True: "是", False: "否"}
    for r in failed:
        lines.append(f"| {r['name']} | {'、'.join(r['fates'])} | {yn[r['extra']]} | {yn[r['valid']]} |")
    lines.extend(
        [
            "",
            "## 规则命中的记录原来是否通过",
            "",
            (
                "每份记录在一行里最多计一次，可以同时触发多行。前四行只看报告复核，日志时间窗核查另列。"
                "检查项记录的是可观察现象，不能据此认定结论错误。"
            ),
            "",
            "| 复核状态或现象 | 原已通过 | 原未通过 | 涉及不同题数 |",
            "| --- | ---: | ---: | ---: |",
        ]
    )

    def count(label, group):
        passed = sum(r["passed"] for r in group)
        lines.append(f"| {label} | {passed} | {len(group) - passed} | {questions(group)} |")

    for label, state in (("有核查点", "review"), ("未触发", "no_flags"), ("弃权", "abstain")):
        count(label, [r for r in rows if r["state"] == state])
    count("允许修改", [r for r in rows if r["editable"]])
    checks = {**GUIDE, **WINDOW_GUIDE}
    for code in sorted(set().union(*(r["checks"] for r in rows))):
        count(checks[code][0], [r for r in rows if code in r["checks"]])
    lines.extend(["", "## 样本范围", ""])
    for k in sorted({len(r["fates"]) for r in rows}):
        group = [r for r in rows if len(r["fates"]) == k]
        lines.append(
            f"- 含 {k} 项根因的题共 {questions(group)} 道，通过 {sum(r['passed'] for r in group)}/{len(group)} 次。"
        )
    lines.extend(
        [
            "",
            (
                "此处使用已经参与规则开发的 FL 学习样本。同一道题重复调查不增加独立题数。"
                "对照需要在新的独立样本上按题配对，分别记录改对、改错、保持、缺失和弃权。"
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new local Markdown file")
    args = parser.parse_args()
    try:
        text = report(collect())
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(text)
    except (KeyError, ValueError, OSError, AttributeError, TypeError, RecursionError) as exc:
        parser.exit(2, f"Grade audit incomplete ({type(exc).__name__}). Check FL inputs and output path.\n")


if __name__ == "__main__":
    main()
