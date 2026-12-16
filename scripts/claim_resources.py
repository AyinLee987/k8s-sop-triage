"""Review repeated names in cause and exclusion objects of completed FL investigations."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import claim_resources, grading_feedback, holmes_io

_KIND = {
    "service": "Service",
    "pod": "Pod",
    "deployment": "Deployment",
    "statefulset": "StatefulSet",
    "group": "成组提及",
    "unresolved": "对象待核",
}
_RELATION = {
    "different_kind": "资源类型不同",
    "same_reference": "同一资源名",
    "different_name": "同类不同名",
    "unresolved": "范围待核",
}


def collect(run=None):
    expected = trajectory_cost.FILES if run is None else (run + ".json",)
    if not expected or not set(expected) <= set(trajectory_cost.FILES):
        raise ValueError("invalid learning cohort")
    root = trajectory_cost.DEFAULT
    paths = trajectory_cost.sources(root if run is None else root / expected[0])
    if tuple(p.name for p in paths) != expected:
        raise ValueError("incomplete cohort")
    runs = {}
    for path in paths:
        raw = holmes_io.read_response(path)
        if grading_feedback.FIELDS.intersection(raw):
            raise ValueError("unexpected feedback")
        runs[path.stem] = claim_resources.inspect(raw)
    return {"version": 1, "summary": claim_resources.cohort(runs), "runs": runs}


def _label(row):
    suffix = "，另有限定文字" if row.get("qualified_text") else ""
    return f"{row['id']}（{_KIND[row['kind']]}{suffix}）"


def render(report):
    s = report["summary"]
    lines = [
        f"{s['runs']} 份调查，{s['states'].get('ready', 0)} 份可读。{s['with_overlap']} 份两侧都提到同名服务，共 {s['pairs']} 对。",
        "只比较对象字段里的服务名和开头的资源引用。请分别核对故障机制、时间窗和排除理由。",
    ]
    for name, run in report["runs"].items():
        if run["state"] == "abstain":
            lines.append(f"{name} · 终局或轨迹不可核对，弃权。")
        for row in run["pairs"]:
            root = row["root"]
            lines.append(
                f"{name} · {row['service']} · {_RELATION[row['relation']]} · "
                f"{_label(root)} · {root['mechanism']}  /  {_label(row['exclusion'])}"
            )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--run", choices=[Path(name).stem for name in trajectory_cost.FILES])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        data = collect(args.run)
        print(json.dumps(data, sort_keys=True, allow_nan=False) if args.json else render(data))
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        IndexError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        parser.exit(2, "Cannot verify the requested learning records.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
