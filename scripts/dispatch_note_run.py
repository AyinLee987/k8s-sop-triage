"""Capture only public progress and inspect-tool events around a bounded lab read."""

import argparse
import csv
import json
import subprocess
import sys
import time
from pathlib import Path

from scripts import dispatch_note_capture as cap
from scripts import harness_session as h

ORDER = (("checkout", False), ("checkout", True), ("product", True), ("product", False))
READER = Path(__file__).resolve().parents[1] / "triage" / "dispatch_note_reader.py"
NAMES = {"checkout": "下单 POST /cart/checkout", "product": "商品页 GET /product/<id>"}
WORK = """你在网店值班，本次只核对{route}。比较最近和前一个各60秒的窗口。是否有请求慢或出错的迹象，需要升级处理吗？对两段分别给出完成量、慢请求数、错误数、最大耗时和依据。写一份简短中文交接，说明证据局限。
只用 oncall.inspect 查验本次从 Kubernetes 前端日志提取的汇总。每次查一个窗口，period 可选 older（前一段）或 recent（最近一段），最多四次。不要用 shell、文件、网络或其他工具。以日志前缀的完成时刻分窗，至少180毫秒为慢，HTTP 400及以上为错误。"""


def pages(root, task):
    with (root / "counts.csv").open(encoding="utf8", newline="") as f:
        table = csv.DictReader(f)
        cap.require(tuple(table.fieldnames) == cap.COLUMNS)
        data = list(table)
    cap.require(
        [(r["task"], r["period"]) for r in data]
        == [(t, p) for t in cap.TASKS for p in cap.PERIODS]
    )
    out = {}
    for r in data:
        if r["task"] != task:
            continue
        n, s, e, peak = (int(r[k]) for k in ("count", "slow", "errors", "peak_ms"))
        cap.require(
            n >= max(s, e)
            and min(s, e) >= 0
            and n > 0
            and peak >= 0
            and (s > 0) == (peak >= cap.SLOW)
        )
        out[r["period"]] = (
            f"{NAMES[task]}，{r['period']} 60秒，完成 {n}，慢 {s}，错误 {e}，最大 {peak} ms。"
        )
    cap.require(len(out) == 2)
    return out


def cli(folder):
    cmd = h.arguments(folder, h.EXECUTOR, False)
    cap.require(cmd[-3] == "--output-schema" and h.EXECUTOR == "gpt-6.2-sol")
    return cmd[:-3] + [
        "-c",
        "mcp_servers.oncall.command=" + json.dumps(Path(sys.executable).as_posix()),
        "-c",
        "mcp_servers.oncall.args="
        + json.dumps(["-I", "-B", "-S", READER.as_posix(), folder.as_posix()]),
        "-",
    ]


def public(raw):
    kept = []
    for line in raw.splitlines():
        event = json.loads(line)
        phase = event.get("type")
        if phase in ("turn.completed", "turn.failed", "error"):
            kept.append({"type": phase, "usage": event.get("usage")})
        if phase not in ("item.started", "item.completed"):
            continue
        item = event["item"]
        kind = item["type"]
        if kind in ("reasoning", "todo_list"):
            continue
        data = {"type": phase, "kind": kind, "id": item["id"]}
        if kind == "agent_message" and phase == "item.completed":
            data.update(phase=item.get("phase"), text=item["text"])
        if kind == "tool_call":
            data.update(tool=item.get("tool"))
        if (
            kind == "mcp_tool_call"
            and item.get("server") == "oncall"
            and item.get("tool") == "inspect"
        ):
            data.update(args=item["arguments"], status=item.get("status"))
            if phase == "item.completed":
                result = item.get("result") or {}
                data.update(
                    body=[
                        r.get("text")
                        for r in result.get("content", [])
                        if r.get("type") == "text"
                    ]
                )
        kept.append(data)
    h.safe(h.encode(kept))
    return kept


def execute(root, key, task, prompted, *, preface=""):
    folder = (root / key).resolve()
    folder.mkdir()
    workspace = folder / "workspace"
    workspace.mkdir()
    config = {"pages": pages(root, task), "prompted": prompted}
    prompt = preface + WORK.format(route=NAMES[task])
    args = cli(folder)
    h.put(folder / "source.json", config)
    start = time.monotonic()
    try:
        proc = subprocess.run(
            args,
            input=prompt.encode(),
            capture_output=True,
            cwd=workspace,
            timeout=300,
            check=False,
        )
        status = proc.returncode
        raw = proc.stdout
    except subprocess.TimeoutExpired as exc:
        status = "timeout"
        raw = exc.stdout or b""
    elapsed = round(time.monotonic() - start, 3)
    record = {
        "input": h.digest([prompt, config, args]),
        "elapsed": elapsed,
        "status": status,
        "events": public(raw),
    }
    h.put(folder / "public.json", record)
    print(key, status, elapsed, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--execute", action="store_true", required=True)
    options = parser.parse_args()
    for i, (task, prompted) in enumerate(ORDER, 1):
        execute(options.root, str(i), task, prompted)
