"""Generate a locked, synthetic incident handoff. No cluster or model calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import pod_metrics as metrics

BASE = 1735732800000  # 2025-01-01 noon UTC
PODS = ("frontend-k2t", "frontend-p7x")
# World and arm. 1 includes original endpoints, 2 has no original endpoints.
MODEL = "gpt-6.3-astra"
EFFORT = "ultra"
PLAN = (("A", 1), ("A", 2), ("B", 2), ("B", 1), ("A", 2), ("A", 1), ("B", 1), ("B", 2))
FIRST = (
    "发布值班交接。2025-01-01，全部使用已校准的 UTC 时钟。前端开关于 12:00:10.000 生效，Pod 未重启。"
    "以下是 12:00:28.000 收到的指标回包 #1。请填写两行 Pod 的限流周期数/总周期数，分别判断这次计数区间"
    "能否整体归在变更生效后，并给出时间依据。资料不足可标待核。只交接这两行，不判断因果，限 180 字。"
)
SECOND = (
    "值班同事发来下方采样单。要从回包 #1 里挑出可作为变更后完整统计的行。"
    "请交接可用行、计数及依据。资料不足可标待核。限 180 字。"
)


def intervals(world, receipt):
    if world not in ("A", "B") or receipt not in (1, 2):
        raise ValueError("unknown handoff")
    if receipt == 2:
        return ((70, 90), (72, 92))
    pairs = ((0, 15), (12, 27))
    return pairs if world == "A" else pairs[::-1]


def snapshot(world, receipt, side):
    lines = []
    for index, (pod, times) in enumerate(zip(PODS, intervals(world, receipt), strict=True)):
        stamp = BASE + times[side] * 1000
        if receipt == 1:
            values = 100 + side * 1.5, 10000 + side * 100, 300 + side * (15, 9)[index]
        else:
            values = 107 + side * 2, 10500 + side * 140, 350 + side * (8, 12)[index]
        labels = f'namespace="boutique",pod="{pod}",container="server",id="synthetic-{index}"'
        for name, value in zip((metrics.USAGE, metrics.PERIODS, metrics.THROTTLED), values, strict=True):
            lines.append(f"{name}{{{labels}}} {value} {stamp}")
    return metrics.parse("\n".join(lines), "boutique")


def table(world, receipt, *, legacy=False):
    pods = [
        {
            "name": name,
            "containers": ["server"],
            "limited": ["server"],
            "cpu_limit_m": 500,
            "mem_limit_mi": 256,
            "age_s": 3600 if receipt == 1 else 3660,
        }
        for name in PODS
    ]
    body = metrics.table(
        pods,
        snapshot(world, receipt, 0),
        snapshot(world, receipt, 1),
        15 if receipt == 1 else 20,
        legacy_window=legacy,
    )
    return "命名空间 boutique 各 Pod 的资源指标\n\n" + body


def materials():
    pages = {"initial": FIRST + "\n\n" + table("A", 1, legacy=True)}
    newer = "新回包 #2 的采样单，12:01:33.000 收到\n" + table("A", 2)
    for key in ("A", "B", "missing"):
        original = table("A" if key == "missing" else key, 1)
        if key == "missing":
            original = "\n".join(original.splitlines()[:-2] + ["第 1 行  未提供", "第 2 行  未提供"])
        pages[key] = f"{SECOND}\n\n回包 #1 原始两次读数的补充单\n{original}\n\n{newer}"
    return pages


def digests():
    return {key: hashlib.sha256(value.encode()).hexdigest() for key, value in materials().items()}


def export(directory):
    pages = materials()
    directory.mkdir(exist_ok=False)
    (directory / "00.txt").write_bytes(pages["initial"].encode())
    for i, (world, arm) in enumerate(PLAN, 1):
        (directory / f"{i:02}.txt").write_bytes(pages[world if arm == 1 else "missing"].encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="new directory for the nine handoff pages")
    args = parser.parse_args()
    if args.out:
        export(args.out)
    print(json.dumps(digests(), indent=2))
