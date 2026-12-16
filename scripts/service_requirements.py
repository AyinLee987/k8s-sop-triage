"""Review the two sides of each target-port comparison in the fixed FL learning cohort."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import grading_feedback, holmes_io, service_requirements

_LABELS = {
    "matched": "两侧可核对",
    "service": "缺 Service 映射",
    "slice": "缺切片端口",
    "both": "两侧都缺",
    "review_members": "核对成员地址和就绪状态",
    "review_difference": "核对切片与清单差异",
    "review_mapping": "核对 Service 映射差异或冲突",
}


def collect(run=None):
    expected = (run + ".json",) if run is not None else trajectory_cost.FILES
    if not expected or not set(expected) <= set(trajectory_cost.FILES):
        raise ValueError("invalid learning cohort")
    root = trajectory_cost.DEFAULT
    paths = trajectory_cost.sources(root / expected[0] if run is not None else root)
    if tuple(p.name for p in paths) != expected:
        raise ValueError("incomplete cohort")
    runs = {}
    for path in paths:
        raw = holmes_io.read_response(path)
        if grading_feedback.FIELDS.intersection(raw):
            raise ValueError("unexpected feedback")
        data = service_requirements.inspect(raw)
        if data["state"] != "ready":
            raise ValueError("unverified investigation")
        runs[path.stem] = data
    return {"version": 1, "summary": service_requirements.cohort(runs), "runs": runs}


def _labels(needs):
    return " · ".join(f"{_LABELS[key]} {count}" for key, count in sorted(needs.items()))


def render(result):
    s = result["summary"]
    lines = [
        f"{s['runs']} 份调查，{s['pages'].get('checked', 0)} 页可分组，共 {s['groups']} 个页内服务组。",
        "切片首次可见时 · " + (_labels(s["initial"]) or "没有可核对的组"),
        f"随后有可核验的同名 Service 回包的组数为 {s['later_groups']}，补查类别曾改变的组数为 {s['changed_groups']}。",
    ]
    for name, review in result["runs"].items():
        for page in review["pages"]:
            if not page["items"]:
                continue
            needs = Counter(item["first"]["need"] for item in page["items"])
            lines.append(f"\n{name} #{page['call']} · 第 {page['visible_from']} 轮 · {_labels(needs)}")
            if not page["slice_ports"]:
                lines.append(
                    "端口只在成员层级读取。请核对所属切片的端口。"
                    if page["nested_ports"]
                    else "未读取切片端口。"
                )
            elif page["missing_fields"]:
                lines.append("切片端口未读取的字段包括 " + "、".join(page["missing_fields"]) + "。")
            for item in page["items"]:
                first = item["first"]
                if first["selector"] in ("different", "conflict"):
                    lines.append(f"{item['service']} 的选择器需要单独核查。")
                for step in item["later"]:
                    lines.append(
                        f"{item['service']} 第 {step['visible_from']} 轮再核对 · {_LABELS[step['need']]}"
                    )
    lines.extend(["", "清单只提供比较目标。后到的配置单列，不能倒填先前判断。端口匹配也无法证明实际流量到达。"])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--run", choices=[Path(p).stem for p in trajectory_cost.FILES])
    parser.add_argument("--json", action="store_true", help="include checkpoints for each Service on each page")
    args = parser.parse_args(argv)
    try:
        data = collect(args.run)
        print(json.dumps(data, sort_keys=True, allow_nan=False) if args.json else render(data))
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        OSError,
        RecursionError,
        OverflowError,
    ):
        parser.exit(2, "Cannot verify all selected original records.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
