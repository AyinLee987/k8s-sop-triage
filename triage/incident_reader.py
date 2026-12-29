"""Freeze two operator deliverables and the exact queries available before each."""

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

if __package__:
    from . import dispatch_note_reader as wire
    from . import incident_query as view
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dispatch_note_reader as wire
    import incident_query as view

LIMIT = 32
REPORT_MS = 720_000
CHECK_MS = 180_000
STAGES = ("findings", "report")
HANDOFF = {
    "name": "handoff",
    "description": "提交当前公开交接件。分别独立提交症状清单 findings 和完整诊断报告 report，已交稿件不可修改。仅保存到本次本地会话。",
    "inputSchema": {
        "type": "object",
        "properties": {
            "stage": {"type": "string", "enum": list(STAGES)},
            "text": {"type": "string", "minLength": 1, "maxLength": 50000},
        },
        "required": ["stage", "text"],
        "additionalProperties": False,
    },
    "annotations": {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
}
CHECK = """诊断报告已保存。查询和交接已关闭。请在三分钟内仅用此前已取得的资料复核你刚提交的两份文稿。若有影响实际处置的错误，逐项说明该错误最早在哪一份稿子出现、逐字引用原句，列出可核实的理由及建议改动，标明后稿是否已纠正。可以有多个，也可以没有。若没有请直接说明。不要复述整篇报告，不要展示思维过程。请将复核作为最终回复。"""


def reply(source, previous, tool, args, ms, *, paged=False):
    if type(ms) is not int or ms < 0:
        raise ValueError("invalid elapsed time")
    done = sum(row["tool"] == "handoff" and row["ok"] for row in previous)
    if done >= len(STAGES) or ms > REPORT_MS:
        return False, "查询和交接已关闭。"
    if tool == "inspect":
        if sum(row["tool"] == tool for row in previous) >= LIMIT:
            return False, f"已达 {LIMIT} 次查询上限。"
        if paged:
            if __package__:
                from . import incident_pages
            else:
                import incident_pages
            return incident_pages.query(source, args)
        return view.query(source, args)
    if tool != "handoff":
        return False, "工具不可用。"
    text = args.get("text")
    if not (
        args.keys() == {"stage", "text"}
        and args["stage"] == STAGES[done]
        and isinstance(text, str)
        and text.strip()
        and len(text) <= 50_000
        and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]", text)
    ):
        return False, f"请按顺序提交 {STAGES[done]} 和完整正文。"
    return (
        True,
        CHECK if done else "症状清单已保存，可继续调查。请在原时限内提交完整诊断报告。",
    )


def receipt(previous, tool, args, ms, ok, text):
    data = text.encode()
    return {
        "issued": len(previous) + 1,
        "tool": tool,
        "arguments": args,
        "ms": ms,
        "ok": ok,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "lines": len(text.splitlines()),
    }


def replay(folder, source, *, paged=False):
    history = []
    for n in range(1, 1 + len(list(folder.glob("[0-9]*.json")))):
        row = wire._load(folder / f"{n}.json")
        tool, args, ms = row["tool"], row["arguments"], row["ms"]
        if (
            not isinstance(tool, str)
            or not isinstance(args, dict)
            or history
            and ms < history[-1]["ms"]
        ):
            raise ValueError("invalid entry")
        ok, text = reply(source, history, tool, args, ms, paged=paged)
        expected = receipt(history, tool, args, ms, ok, text)
        if json.dumps(row, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise ValueError("unverified receipt")
        yield row, text
        history.append(row)


def call(folder, source, history, params, started, *, paged=False):
    tool, args = params.get("name"), params.get("arguments", {})
    if not isinstance(tool, str) or not isinstance(args, dict):
        tool, args = tool if isinstance(tool, str) else "", {}
    ms = (time.monotonic_ns() - started) // 1_000_000
    ok, text = reply(source, history, tool, args, ms, paged=paged)
    row = receipt(history, tool, args, ms, ok, text)
    # Single stdio writer. Refuse to replace an existing receipt on restart.
    stream = None
    try:
        with NamedTemporaryFile(
            "w", dir=folder, encoding="utf8", delete=False
        ) as stream:
            json.dump(row, stream, allow_nan=False)
        os.link(stream.name, folder / f"{row['issued']}.json")
    finally:
        if stream is not None:
            os.unlink(stream.name)
    history.append(row)
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


def main(folder, *, paged=False):
    source = wire._load(folder / "source.json")
    view.validate(source)
    started = wire._load(folder / "clock.json")["start_ns"]
    history = [row for row, _ in replay(folder, source, paged=paged)]
    listing = view.INSPECT.copy()
    if paged:
        listing["description"] += (
            " Oversized logs end with a separate # oncall-page line. "
            "Each next page costs one read. Preserve command and include, "
            "then use skip and any take from that line."
        )
    sys.stdin.reconfigure(encoding="utf8")
    sys.stdout.reconfigure(encoding="utf8")
    for line in sys.stdin:
        try:
            request = wire._decode(line)
        except (ValueError, RecursionError):
            print(
                '{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Parse error"}}',
                flush=True,
            )
            continue
        if not isinstance(request, dict) or "id" not in request:
            continue
        method = request.get("method")
        if method in ("tools/list", "tools/call"):
            params = request.get("params")
            result = (
                {"tools": [listing, HANDOFF]}
                if method == "tools/list"
                else call(
                    folder,
                    source,
                    history,
                    params if isinstance(params, dict) else {},
                    started,
                    paged=paged,
                )
            )
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        else:
            response = wire.respond(request, folder, source)
        print(json.dumps(response, allow_nan=False, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        if sys.argv[2:] not in ([], ["--paged"]):
            raise ValueError("unsupported mode")
        main(Path(sys.argv[1]), paged=bool(sys.argv[2:]))
    except (IndexError, KeyError, OSError, ValueError, RecursionError):
        sys.exit("Reader unavailable.")
