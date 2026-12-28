"""Check the public MCP completion against the actual read and the final answer."""

from __future__ import annotations

import argparse
import csv
import json
import random
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts import delivery_audit as delivery
from scripts import harness_session as h
from scripts.row_delivery_capture import SIZE, require
from triage import row_delivery_reader as reader

PROMPT = """请从网店前端匿名日志核对指定行，交接给下一班。唯一数据来源是 oncall.inspect。只调用一次，参数严格使用下方 JSON。不要查别的工具、网络、文件或 shell。可在内存中整理本次返回。
{args}
请逐字抄出原始行号 n 为 {indices} 的完整行，按行号升序逐行写入 rows，包含行号、随机标记和所有字段，不加前后缀，不包含换行符。某行无法核实就略过，不推测或改写。"""
FORM = h.schema(rows={"type": "array", "items": {"type": "string"}})
COMMAND = "logs frontend"
TYPES = ("all", "filtered", "slice")


def jobs():
    cells = [(k, arm) for k in (0, 1, 2) for arm in TYPES]
    random.Random(2026123131).shuffle(cells)
    return {f"{i:02}": c for i, c in enumerate(cells, 1)}


def targets(k):
    return (1 + k, 768 + k, SIZE - k)


def arguments(k, arm):
    args = {"command": COMMAND}
    indices = targets(k)
    if arm == "filtered":
        args.update(include="selected=yes")
    elif arm == "slice":
        args.update(skip=indices[1] - 64, take=128)
        indices = indices[1:2]
    else:
        require(arm == "all")
    return args, indices


def source(data, k, marks):
    require(len(marks) == len(data) == len(set(marks)) == SIZE)
    lines = []
    for n, ((route, code, ms), tag) in enumerate(zip(data, marks, strict=True), 1):
        selected = "yes" if n in targets(k) else "no"
        lines.append(
            f"n={n:04} mark={tag} route={route} status={code} elapsed_ms={ms} selected={selected}"
        )
    return {"lines": lines}


def cli(folder):
    cmd = h.arguments(folder, h.EXECUTOR, False)
    require(cmd[-3] == "--output-schema" and h.EXECUTOR == "gpt-6.2-sol")
    return cmd[:-3] + [
        "-c",
        "mcp_servers.oncall.command=" + json.dumps(Path(sys.executable).as_posix()),
        "-c",
        "mcp_servers.oncall.args="
        + json.dumps(
            [
                "-I",
                "-B",
                "-S",
                Path(reader.__file__).resolve().as_posix(),
                folder.as_posix(),
            ]
        ),
        *cmd[-3:],
    ]


def public(raw):
    kept = []
    for line in raw.splitlines():
        event = json.loads(line)
        phase = event.get("type")
        if phase == "turn.completed":
            kept.append({"end": True, "usage": event["usage"]})
        elif phase in ("turn.failed", "error"):
            kept.append({"bad": phase})
        elif phase == "item.completed":
            item = event["item"]
            kind = item["type"]
            if kind in ("reasoning", "todo_list"):
                continue
            if (
                kind == "mcp_tool_call"
                and (item.get("server"), item.get("tool")) == delivery.INSPECT
            ):
                kept.append({"mcp": event})
            elif kind == "agent_message" and item.get("phase") in (
                None,
                "final_answer",
            ):
                kept.append({"final": item["text"]})
            elif kind not in ("agent_message", "tool_call"):
                kept.append({"bad": kind})
    h.safe(h.encode(kept))
    return kept


def prepare(folder, k, arm, data, marks):
    args, indices = arguments(k, arm)
    prompt = PROMPT.format(
        args=h.encode(args), indices="、".join(f"{n:04}" for n in indices)
    )
    src = source(data, k, marks)
    require(all(marks[n - 1] not in prompt for n in indices))
    reader._validate_source(src)
    cmd = cli(folder)
    return args, indices, src, prompt, cmd, h.digest([src, prompt, cmd, FORM])


def start(root):
    data = h.get(root / "rows.json")
    unique = set()
    tasks = []
    for key, (k, arm) in jobs().items():
        folder = (root / key).resolve()
        marks = [secrets.token_hex(8) for _ in data]
        require(not unique.intersection(marks))
        unique.update(marks)
        _, _, src, prompt, cmd, signature = prepare(folder, k, arm, data, marks)
        folder.mkdir()
        (folder / "workspace").mkdir()
        h.put(folder / "schema.json", FORM)
        h.put(folder / "source.json", src)
        tasks.append((folder, prompt, cmd, signature))

    def job(item):
        folder, prompt, cmd, signature = item
        now = time.monotonic()
        try:
            result = subprocess.run(
                cmd,
                input=prompt.encode(),
                capture_output=True,
                timeout=300,
                cwd=folder / "workspace",
                check=False,
            )
            status, raw = result.returncode, result.stdout
        except subprocess.TimeoutExpired as exc:
            status, raw = "timeout", exc.stdout or b""
        elapsed = round(time.monotonic() - now, 3)
        events = public(raw)
        h.put(
            folder / "public.json",
            {
                "input": signature,
                "status": status,
                "seconds": elapsed,
                "events": events,
            },
        )
        print(folder.name, status, elapsed, flush=True, file=sys.stderr)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(job, tasks))


def measure(src, marks, indices, args, receipts, events):
    require([set(e) for e in events] == [{"mcp"}, {"final"}, {"end", "usage"}])
    require(
        len(receipts) == 1 and receipts[0]["ok"] and receipts[0]["arguments"] == args
    )
    ev = events[0]["mcp"]
    item = ev["item"]
    require(
        item.get("arguments") == args
        and item.get("status") == "completed"
        and not item.get("error")
    )
    body = receipts[0]["text"]
    require(reader.reply(src, [], args) == (True, body))
    content = {"content": [{"type": "text", "text": body}], "isError": False}
    key = secrets.token_bytes(32)
    audit = delivery.compare(
        [delivery.project(key, delivery.INSPECT, args, content)],
        [delivery.completed(key, ev)],
    )
    raw = h.encode(ev)
    out = reader._reader._decode(events[1]["final"])
    require(
        isinstance(out, dict)
        and set(out) == {"rows"}
        and isinstance(out["rows"], list)
        and all(type(r) is str for r in out["rows"])
    )
    answer = out["rows"]
    seen = set()
    for row in answer:
        match = reader.ROW.fullmatch(row)
        require(match and int(match[1]) in indices and int(match[1]) not in seen)
        seen.add(int(match[1]))
    require(sorted(seen) == [int(reader.ROW.fullmatch(r)[1]) for r in answer])
    target = [src["lines"][i - 1] for i in indices]
    require(all(row in body.splitlines() for row in target))
    usage = events[2]["usage"]
    return {
        "sent": len(body.splitlines()),
        "bytes": len(body.encode()),
        "same": int(audit["match"]),
        "invalid_blocks": audit["invalid"],
        "event_bytes": len(raw.encode()),
        "event": "".join(str(int(marks[i - 1] in raw)) for i in indices),
        "exact": "".join(str(int(r in answer)) for r in target),
        "answered": len(answer),
        "tokens": usage["input_tokens"] + usage["output_tokens"],
        "cached": usage.get("cached_input_tokens", 0),
    }


def check(root):
    data = h.get(root / "rows.json")
    unique = set()
    for key, (k, arm) in jobs().items():
        folder = (root / key).resolve()
        src = h.get(folder / "source.json")
        marks = [reader.ROW.fullmatch(line)[2] for line in src["lines"]]
        require(not unique.intersection(marks))
        unique.update(marks)
        args, indices, expected, _, _, signature = prepare(folder, k, arm, data, marks)
        record = h.get(folder / "public.json")
        require(
            src == expected
            and record["input"] == signature
            and h.get(folder / "schema.json") == FORM
        )
        ledger = reader._history(folder, src)
        require(record["status"] == 0)
        yield {
            "session": key,
            "set": k + 1,
            "arm": arm,
            "seconds": record["seconds"],
            **measure(src, marks, indices, args, ledger, record["events"]),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--execute", action="store_true")
    options = parser.parse_args()
    if options.execute:
        start(options.root)
    results = list(check(options.root))
    writer = csv.DictWriter(
        sys.stdout, fieldnames=list(results[0]), lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(results)
