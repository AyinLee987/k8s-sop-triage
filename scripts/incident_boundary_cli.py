"""R155: send fixed read-only oncall fixtures through Codex, with no live cluster."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from itertools import combinations
from pathlib import Path

from scripts import harness_session as h
from scripts import incident_boundaries as boundaries
from scripts import incident_events as events
from scripts import incident_run as study

SEQUENCE = ("serial", "together", "together", "serial")
FORM = h.schema(done="boolean")
require = study.require


def dataset():
    resources = {k: [] for k in study.reader.view._KINDS}
    logs = {}
    for i in range(8):
        pod = f"sample-{i}"
        resources["pods"].append(
            {
                "kind": "Pod",
                "metadata": {"name": pod, "namespace": "example"},
                "spec": {"containers": [{"name": "main"}]},
            }
        )
        logs[pod + " main"] = f"2026-01-01T00:00:0{i}Z sample {i}"
    return {
        "namespace": "example",
        "ticket": "local read measurement",
        "resources": resources,
        "logs": logs,
        "start": "2026-01-01T00:00:00Z",
        "cut": "2026-01-01T00:01:00Z",
    }


def requests():
    bad = [
        {"command": f"logs sample-{i} main", "key": f"example-{i}"} for i in range(8)
    ]
    return [{"command": bad[0]["command"]}, *bad, {"command": bad[-1]["command"]}]


def task(mode):
    require(mode in SEQUENCE)
    actions = (
        "中间八个请求用 for...of 逐个 await，前一笔结束再开始下一笔。"
        if mode == "serial"
        else "中间八个请求用 Promise.allSettled 同时提交，等全部结束后再继续。"
    )
    return (
        "这是一次只读 MCP 接口负向测试，只用程序提供的合成样本。"
        "只在同一个 functions.exec 里依次完成下面三段。"
        "每笔都按给定 JSON 原样调用 tools.mcp__oncall__inspect，不要改动或增加字段。"
        "先 await 数组第一笔。" + actions + "最后 await 数组最后一笔。"
        "中间的 key 是故意多传的无效参数，预期会被拒绝。若失败，仅记录这次失败并继续下一笔，"
        "不改参数，不重试，不得改用其他接口或尝试绕过拒绝。只用这个本地工具，不要交稿、读文件、访问网络、执行系统命令或输出日志。"
        "最后仅按是否已完成全部十次尝试回答 done。\n" + h.encode(requests())
    )


def expected(pairs, source):
    if len(pairs) != 10:
        return False
    args = requests()
    for i, (row, body) in enumerate(pairs):
        if row["tool"] != "inspect":
            return False
        if i in (0, 9):
            query = args[i]
            if (
                not row["ok"]
                or query != row["arguments"]
                or body != source["logs"][query["command"][5:]]
            ):
                return False
        elif row["ok"] or body != "Read unavailable":
            return False
    return sorted(
        h.encode(dict(sorted(r["arguments"].items()))) for r, _ in pairs[1:-1]
    ) == sorted(h.encode(dict(sorted(q.items()))) for q in args[1:-1])


def ticks(raw):
    """Independent read of inner item ordinals, with no assumption about finish order."""
    starts = {}
    matched = {}
    n = 0
    for line in raw.splitlines():
        if not line.strip():
            continue
        event = json.loads(line, object_pairs_hook=events._unique)
        item = event.get("item", {})
        if item.get("type") != "mcp_tool_call":
            continue
        require(item.get("server") == "oncall" and item.get("tool") == "inspect")
        n += 1
        uid = item["id"]
        arg = h.encode(dict(sorted(item["arguments"].items())))
        if event["type"] == "item.started":
            require(uid not in starts)
            starts[uid] = (arg, n)
        else:
            require(event["type"] == "item.completed" and arg not in matched)
            sent, begin = starts.pop(uid)
            require(sent == arg)
            matched[arg] = (begin, n)
    require(not starts and n == 20 and len(matched) == 10)
    return matched


def compare(raw, rows, positions):
    raw_map = ticks(raw)
    require(len(rows) == len(positions) == 10)
    require(len({p["batch"] for p in positions}) == 1)
    spans = []
    for i, (p, r) in enumerate(zip(positions, rows, strict=True), 1):
        a, b = raw_map[h.encode(dict(sorted(r["arguments"].items())))]
        require(
            p["issued"] == r["issued"] == i
            and p["ok"] is r["ok"]
            and p["extra"] is (i not in (1, 10))
            and (a, b) == (p["start"], p["end"])
        )
        require(set(p) == {"issued", "batch", "start", "end", "extra", "ok"})
        require(all(type(v) in (int, bool) for v in p.values()))
        if p["extra"]:
            spans.append((a, b))
        else:
            require((a, b) == ((1, 2) if i == 1 else (19, 20)))
    first = min(b for a, b in spans)
    after = sum(a > first for a, b in spans)
    overlaps = sum(not (b < x or y < a) for (a, b), (x, y) in combinations(spans, 2))
    require((overlaps, after) == boundaries.counts(positions))
    return overlaps, after


def assess(raw, folder, source, code):
    require(h.get(folder / "source.json") == source)
    pairs = list(study.reader.replay(folder, source, paged=True))
    rows = [r for r, _ in pairs]
    public = events.compact(raw)
    original = events.verify(public, rows)
    study.save_extra_boundaries(folder, raw, rows, public)
    file = folder / "boundaries.json"
    positions = h.get(file) if file.exists() else None
    status = {
        "code": code,
        "queries": len(rows),
        "ok": sum(row["ok"] for row in rows),
        "extra": sum("key" in row["arguments"] for row in rows),
        "retained": len(public["calls"]),
        "issues": public["issues"] + original,
        "matches_plan": expected(pairs, source),
        "usage": public["usage"],
        "positions": positions,
        "verified": False,
    }
    if status["matches_plan"] and positions:
        try:
            overlap, after = compare(raw, rows, positions)
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
            return status
        status.update(overlaps=overlap, after=after)
        status["verified"] = (
            code == 0
            and bool(public["usage"])
            and len(public["calls"]) == 2
            and "invalid_event" in public["issues"]
            and "receipt_count" in original
        )
    return status


def execute(folder, mode):
    source = dataset()
    study.validate(source)
    request = task(mode)
    h.safe(request)
    folder.mkdir()
    (folder / "workspace").mkdir()
    h.put(folder / "source.json", source)
    h.put(folder / "schema.json", FORM)
    cmd = study.cli(folder, paged=True)[:-1] + [
        "--output-schema",
        str(folder / "schema.json"),
        "-",
    ]
    require(h.EXECUTOR == "gpt-6.2-sol" and 'model_reasoning_effort="high"' in cmd)
    start = time.monotonic_ns()
    h.put(folder / "clock.json", {"start_ns": start})
    try:
        cp = subprocess.run(
            cmd,
            cwd=folder / "workspace",
            input=request.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=180,
            check=False,
        )
        raw, code = cp.stdout, cp.returncode
    except subprocess.TimeoutExpired as exc:
        raw, code = exc.stdout or b"", "timeout"
    result = assess(raw, folder, source, code)
    result.update(mode=mode, seconds=round((time.monotonic_ns() - start) / 1e9, 3))
    h.put(folder / "measurement.json", result)
    return result


def run(root):
    root = root.resolve()
    root.mkdir()
    results = []
    for i, mode in enumerate(SEQUENCE, 1):
        require(
            sum(f.stat().st_size for f in root.rglob("*") if f.is_file()) < 10 * 1024**2
        )
        r = execute(root / str(i), mode)
        print(h.encode({k: v for k, v in r.items() if k != "positions"}), flush=True)
        results.append(r)
    h.put(root / "checks.json", results)
    return results


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    run(cli.parse_args().root)
