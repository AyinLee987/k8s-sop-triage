"""Distinguish log queries with byte-identical empty replies using private same-call observations."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_filter_counts_repro as trial
from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import log_filter_choice as choice
from triage import log_stages


def examples():
    # Same four messages, same formatter metadata, only the association to time changes.
    for key, stamps in (
        ("include", (250, 1300, 1400, 1500)),
        ("exclude", (1300, 250, 1400, 1500)),
        ("both", (1300, 1400, 250, 1500)),
        ("either", (250, 500, 1300, 1500)),
        ("window", (1200, 1300, 1400, 1500)),
        ("clock", (None, 1300, 1400, 1500)),
    ):
        content = ("ok", "error retry", "ok retry", "error")
        yield (
            key,
            stages.Case(tuple(zip(stamps, content, strict=True)), include="error", exclude="retry", limit=1),
        )


def _require(ok):
    if not ok:
        raise ValueError("unexpected empty-page decision")


def reproduce(source):
    api = pinned._load(source)
    replies = []
    decisions = []
    for expected, case in examples():
        response, info = trial._observe(api, case, choice.diagnose)
        params, status, text = response
        _require(status == "no_data" and info["check"] == expected)
        replies.append(response)
        controls = {}
        # Run the independent oracle on the same synthetic input only after the decision.
        for remove in ("include", "exclude", "both"):
            control = replace(
                case, **({remove: None} if remove != "both" else {"include": None, "exclude": None})
            )
            actual = stages._measure(api, stages.render(api, control), control)
            controls[remove] = {"eligible": actual["before_limit"], "shown": actual["shown"]}
        if groups := info.get("groups"):
            _require(not info["bypassed"])
            for key in ("include", "exclude"):
                _require(groups[key] == controls[key]["eligible"])
            _require(sum(groups.values()) == controls["both"]["eligible"])
        else:
            _require(not info["inside"] and controls["both"]["eligible"] == info["bypassed"])
        old = log_stages.parse_page(params, text)
        _require(old and old["total"] == 4 and old["matched"] == 2 and old["excluded"] == 1)
        decisions.append({"counts": info, "note": choice.describe(info), "controls": controls})
    _require(len(replies) == 6 and all(r == replies[0] for r in replies))
    _require(len({r["note"] for r in decisions}) == len(replies))
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "scenarios": len(replies),
        "distinct_originals": 1,
        "controls": sum(len(d["controls"]) for d in decisions),
        "decisions": decisions,
    }


def render(report):
    lines = [
        "# 同一张空页，六种检查方向",
        "",
        "以下为隔离合成实验。六次查询的参数、四行内容与空回包都相同，只有每行对应的容器时间不同。",
        "每次包含条件命中两行，排除一行，另一行因时间不符被过滤。原回包无法分开这六种情况。",
        "",
        "独立重放时保持时间判断不变。表中先列展示上限前的可用行数，最后一列列出全清后实际看到的行数。",
        "",
        "| 编号 | 只去包含 | 只去排除 | 全清 | 全清后实显 |",
        "|---|---:|---:|---:|---:|",
    ]
    for i, item in enumerate(report["decisions"], 1):
        a, b, c = (item["controls"][key] for key in ("include", "exclude", "both"))
        lines.append(f"| {i} | {a['eligible']} | {b['eligible']} | {c['eligible']} | {c['shown']} |")
    lines.extend(["", "## 只依据单次调用计数给出的提示", ""])
    lines.extend(f"{i}. {r['note']}" for i, r in enumerate(report["decisions"], 1))
    lines.extend(
        ["", "绕过时间判断的行可能被显示，但没有可靠的容器时刻。以上数据无法判断某行与故障是否相关。", ""]
    )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = reproduce(args.source)
    except (ValueError, ImportError, OSError, TypeError, IndexError, KeyError, AttributeError):
        parser.error("cannot reproduce fixed synthetic log choices")
    print(
        json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
        if args.json
        else render(result).rstrip()
    )


if __name__ == "__main__":
    main()
