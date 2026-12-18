"""Review adjacent payment and mail markers on visible checkout pages, without inferring RPC durations."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import median

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import checkout_markers, holmes_io

_MS = 1_000_000


def describe(page, bounds):
    values = [p["gap_ns"] for p in page["gaps"]]
    page["min_ns"] = min(values)
    page["median_ns"] = median(values)
    page["max_ns"] = max(values)
    page["shape_counts"] = dict(sorted(Counter(p["shape"] for p in page["gaps"]).items()))
    if bounds:
        low, high = bounds
        page["within"] = sum(low * _MS <= n <= high * _MS for n in values)


def collect(run=None, bounds=None):
    names = (run + ".json",) if run is not None else trajectory_cost.FILES
    if not names or not set(names) <= set(trajectory_cost.FILES):
        raise ValueError("unsupported run")
    if bounds is not None and (
        len(bounds) != 2 or not all(type(n) is int for n in bounds) or not 0 <= bounds[0] <= bounds[1]
    ):
        raise ValueError("invalid interval")
    root = trajectory_cost.DEFAULT
    paths = trajectory_cost.sources(root / names[0] if run is not None else root)
    if tuple(p.name for p in paths) != names:
        raise ValueError("unexpected checkout cohort")
    runs = {}
    shapes = Counter()
    for file in paths:
        view = checkout_markers.inspect(holmes_io.read_response(file))
        runs[file.stem] = view
        for page in view["pages"]:
            describe(page, bounds)
            shapes.update(page["shape_counts"])
    return {
        "version": 1,
        "between_ms": list(bounds) if bounds else None,
        "summary": {
            "runs": len(runs),
            "reviewed": sum(r["state"] == "ready" for r in runs.values()),
            "with_gaps": sum(bool(r["pages"]) for r in runs.values()),
            "pages": sum(len(r["pages"]) for r in runs.values()),
            "adjacent": sum(shapes.values()),
            "shape_counts": dict(sorted(shapes.items())),
        },
        "runs": runs,
    }


def render(data):
    s = data["summary"]
    lines = [
        f"{s['runs']} 份记录，{s['reviewed']} 份可复核，{s['with_gaps']} 份出现相邻标记。",
        f"共 {s['pages']} 页、{s['adjacent']} 对。不同页可能重复显示同一段日志。",
    ]
    bounds = data["between_ms"]
    for run, view in data["runs"].items():
        for p in view["pages"]:
            filters = "有文本筛选" if p["filtered"] else "无文本筛选"
            shapes = p["shape_counts"]
            lines.extend(
                [
                    f"\n{run} #{p['call']} · 第 {p['visible_from']} 轮可见 · {filters} · 显示 {p['shown']}/{p['available']} 行",
                    (
                        f"支付通过与邮件发送标记相邻 {len(p['gaps'])} 对，"
                        f"最短 {p['min_ns'] / _MS:.6f} 毫秒，中位数 {p['median_ns'] / _MS:.7f} 毫秒，最长 {p['max_ns'] / _MS:.6f} 毫秒。"
                    ),
                    f"连续三行 {shapes.get('triplet', 0)} 对，交错段 {shapes.get('interleaved', 0)} 对，无法分段 {shapes.get('partial', 0)} 对。",
                ]
            )
            if p["omitted"]:
                lines.append(f"另有 {p['omitted']} 行未显示，相邻标记不能证明属于同一订单。")
            if bounds:
                lines.append(f"{bounds[0]} 至 {bounds[1]} 毫秒内有 {p['within']} 对，包含边界。")
    lines.extend(["", "仅核对同一页 checkoutservice 的相邻日志时间，未关联订单或 RPC。"])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", choices=[Path(p).stem for p in trajectory_cost.FILES])
    parser.add_argument(
        "--between-ms",
        type=int,
        nargs=2,
        metavar=("LOW", "HIGH"),
        help="inclusive range in integer milliseconds",
    )
    parser.add_argument(
        "--json", action="store_true", help="include the visible row positions and intervals in nanoseconds"
    )
    args = parser.parse_args(argv)
    try:
        data = collect(args.run, args.between_ms)
        print(json.dumps(data, sort_keys=True, allow_nan=False) if args.json else render(data))
    except (
        ValueError,
        TypeError,
        OSError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(2, "Cannot check checkout pages or interval.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
