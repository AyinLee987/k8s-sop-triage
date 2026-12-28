"""Two ordered, ticket-bound receipts for an isolated stdio MCP session."""

import json
import re
import sys
from pathlib import Path

FIELDS = ("catalog", "local", "outside")
OPTIONS = ("长", "短", "未定")
TICKET = r"[0-9a-f]{16}"
DENIED = "登记未通过，本次已计入次数。"
TOOL = {
    "name": "receipt",
    "description": (
        "按第 1 屏、第 2 屏的顺序登记本屏三段判断，登记成功后获得回执。"
        "issued 填本屏序号，ticket 必须用本屏凭据。catalog 为目录调用，"
        "local 为推荐服务内部其余时间，outside 为推荐服务以外的时间。"
        "共两次登记机会，错误也占次数，前一步未成功不能继续。"
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "issued": {"type": "integer", "enum": [1, 2]},
            "ticket": {"type": "string", "pattern": f"^{TICKET}$"},
            **{key: {"type": "string", "enum": list(OPTIONS)} for key in FIELDS},
        },
        "required": ["issued", "ticket", *FIELDS],
        "additionalProperties": False,
    },
    "annotations": {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
}


def _ticket(value):
    return isinstance(value, str) and re.fullmatch(TICKET, value) is not None


def validate(args, ticket, number) -> bool:
    """Check a single registration against its own screen, without reading a ledger."""
    return (
        type(number) is int
        and number in (1, 2)
        and _ticket(ticket)
        and isinstance(args, dict)
        and set(args) == {"issued", "ticket", *FIELDS}
        and type(args["issued"]) is int
        and args["issued"] == number
        and args["ticket"] == ticket
        and all(args[key] in OPTIONS for key in FIELDS)
    )


def _load(folder):
    replies = json.loads((folder / "replies.json").read_text(encoding="utf8"))
    if not (
        isinstance(replies, list)
        and len(replies) == 2
        and all(
            isinstance(row, dict)
            and set(row) == {"ticket", "text"}
            and _ticket(row["ticket"])
            and isinstance(row["text"], str)
            and row["text"]
            for row in replies
        )
        and replies[0]["ticket"] != replies[1]["ticket"]
    ):
        raise ValueError("invalid receipt input")
    return replies


def _first_ok(folder, first):
    try:
        log = json.loads((folder / "1.json").read_text(encoding="utf8"))
    except (OSError, ValueError, RecursionError):
        return False
    return (
        isinstance(log, dict)
        and set(log) == {"issued", "ok", "text", "arguments"}
        and type(log["issued"]) is int
        and log["issued"] == 1
        and log["ok"] is True
        and log["text"] == first["text"]
        and validate(log["arguments"], first["ticket"], 1)
    )


def receipt(folder, replies, params):
    # A racing second request cannot gain eligibility while reserving its slot.
    ready = _first_ok(folder, replies[0])
    attempt = 1
    while True:
        try:
            stream = (folder / f"{attempt}.json").open("x", encoding="utf8")
            break
        except FileExistsError:
            attempt += 1
    with stream:
        args = params.get("arguments")
        ok = (
            (attempt == 1 or (attempt == 2 and ready))
            and params.get("name") == "receipt"
            and validate(args, replies[attempt - 1]["ticket"], attempt)
        )
        text = replies[attempt - 1]["text"] if ok else DENIED
        json.dump(
            {
                "issued": attempt,
                "ok": ok,
                "text": text,
                "arguments": args if isinstance(args, dict) else {},
            },
            stream,
        )
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


def respond(request, folder, replies):
    method = request.get("method")
    params = request.get("params")
    if not isinstance(params, dict):
        params = {}
    response = {"jsonrpc": "2.0", "id": request["id"]}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "archive", "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        result = receipt(folder, replies, params)
    elif method == "resources/list":
        result = {"resources": []}
    elif method == "resources/templates/list":
        result = {"resourceTemplates": []}
    else:
        response["error"] = {"code": -32601, "message": "Unknown method"}
        return response
    response["result"] = result
    return response


def main(folder):
    replies = _load(folder)
    sys.stdin.reconfigure(encoding="utf8")
    sys.stdout.reconfigure(encoding="utf8")
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except (ValueError, RecursionError):
            print(
                '{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Parse error"}}',
                flush=True,
            )
            continue
        if isinstance(request, dict) and "id" in request:
            print(json.dumps(respond(request, folder, replies)), flush=True)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except (IndexError, OSError, ValueError, RecursionError):
        sys.exit("Receipt reader unavailable.")
