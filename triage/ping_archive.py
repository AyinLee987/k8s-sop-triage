"""R451. Serve one archived PING page over MCP stdio for an isolated seat."""

import hashlib
import json
import sys
import time
from pathlib import Path

PAGES = ("X", "Y")
TOOL = {
    "name": "inspect",
    "description": "只读本笔已归档的 PING 记录。仅有一次调用机会，按工单菜单选择 X 或 Y。",
    "inputSchema": {
        "type": "object",
        "properties": {"page": {"type": "string", "enum": list(PAGES)}},
        "required": ["page"],
        "additionalProperties": False,
    },
    "annotations": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
}


def reply(config, page):
    if page not in PAGES:
        raise ValueError("invalid page")
    data = config[page]
    return f"{page} 页 · {data['route']}，同笔往返 {data['ms']} ms。"


def inspect(wire, config, params, used):
    at = time.time_ns()
    args = params.get("arguments")
    page = args.get("page") if isinstance(args, dict) else None
    if page not in PAGES:
        page = None
    try:
        log = wire.open("x", encoding="utf8")
    except FileExistsError:
        used = True
        log = wire.open("a", encoding="utf8")
    with log:
        ok = (
            not used
            and params.get("name") == TOOL["name"]
            and page is not None
            and args == {"page": page}
        )
        block = reply(config, page) if ok else "请求无效或本次查阅机会已用完。"
        event = {
            "at": at,
            "page": page,
            "ok": ok,
            "digest": hashlib.sha256(block.encode()).hexdigest() if ok else None,
            "ready": time.time_ns(),
        }
        print(json.dumps(event), file=log)
    return {"content": [{"type": "text", "text": block}], "isError": not ok}


def main():
    seat = Path(sys.argv[1])
    if not seat.is_absolute():
        raise ValueError("expected an absolute seat directory")
    config = json.loads((seat / "sample.json").read_text(encoding="utf8"))
    sys.stdin.reconfigure(encoding="utf8")
    sys.stdout.reconfigure(encoding="utf8")
    used = False
    for line in sys.stdin:
        msg = json.loads(line)
        method = msg.get("method")
        params = msg.get("params")
        if not isinstance(params, dict):
            params = {}
        out = {"jsonrpc": "2.0", "id": msg.get("id")}
        if method == "tools/call":
            out["result"] = inspect(
                seat / "wire.jsonl", config, params, used or "id" not in msg
            )
            used = True
        elif "id" not in msg:
            continue
        elif method == "initialize":
            out["result"] = {
                "protocolVersion": params["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "oncall", "version": "1.0"},
            }
        elif method == "tools/list":
            out["result"] = {"tools": [TOOL]}
        elif method == "ping":
            out["result"] = {}
        elif method == "resources/list":
            out["result"] = {"resources": []}
        elif method == "resources/templates/list":
            out["result"] = {"resourceTemplates": []}
        else:
            out["error"] = {"code": -32601, "message": "Method not found"}
        if "id" in msg:
            print(json.dumps(out, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
