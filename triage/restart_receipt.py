"""Ticket-bound restart decisions. Runs as a standalone copy under -I -B -S."""

import json
import re
import sys
from pathlib import Path

FIELDS = ("server", "other")
OPTIONS = ("取", "不取", "待核")
CHOICES = ("native", "unnamed", "named", "skip")
MAX_REASON = 300
TICKET = r"[0-9a-f]{16}"
DENIED = "登记未通过，本次已计入次数。"
TOOL = {
    "name": "receipt",
    "description": (
        "按顺序登记两次，issued 为本屏序号，ticket 为本屏凭据。"
        "server 和 other 分别登记 server 与另一容器是否取上次日志，"
        f"reason 填简短依据（{MAX_REASON} 字以内）。"
        "第 1 次 choice 选 native（原生总数）、unnamed（声明名和计数列表）、"
        "named（另含状态名）或 skip（跳过）。第 2 次的 choice 只能填 done。"
        "错误也占次数，首步未成功不能继续。"
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "issued": {"type": "integer", "enum": [1, 2]},
            "ticket": {"type": "string", "pattern": f"^{TICKET}$"},
            **{key: {"type": "string", "enum": list(OPTIONS)} for key in FIELDS},
            "reason": {"type": "string", "minLength": 1, "maxLength": MAX_REASON},
            "choice": {"type": "string", "enum": [*CHOICES, "done"]},
        },
        "required": ["issued", "ticket", *FIELDS, "reason", "choice"],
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
        and set(args) == {"issued", "ticket", *FIELDS, "reason", "choice"}
        and type(args["issued"]) is int
        and args["issued"] == number
        and args["ticket"] == ticket
        and all(args[key] in OPTIONS for key in FIELDS)
        and isinstance(args["reason"], str)
        and 1 <= len(args["reason"]) <= MAX_REASON
        and bool(args["reason"].strip())
        and args["choice"] in (CHOICES if number == 1 else ("done",))
    )


def text_for(replies, args) -> str:
    """Resolve a validated registration without returning the other choices."""
    number = args.get("issued") if isinstance(args, dict) else None
    if type(number) is not int or number not in (1, 2):
        raise ValueError("invalid receipt request")
    row = replies[number - 1]
    if not validate(args, row["ticket"], number):
        raise ValueError("invalid receipt request")
    return row["choices"][args["choice"]] if number == 1 else row["text"]


def _load(folder):
    replies = json.loads((folder / "replies.json").read_text(encoding="utf8"))
    if not (
        isinstance(replies, list)
        and len(replies) == 2
        and all(isinstance(row, dict) and _ticket(row.get("ticket")) for row in replies)
        and replies[0]["ticket"] != replies[1]["ticket"]
        and set(replies[0]) == {"ticket", "choices"}
        and set(replies[1]) == {"ticket", "text"}
        and isinstance(replies[0]["choices"], dict)
        and set(replies[0]["choices"]) == set(CHOICES)
        and all(
            isinstance(text, str) and text.strip()
            for text in (*replies[0]["choices"].values(), replies[1]["text"])
        )
    ):
        raise ValueError("invalid receipt input")
    return replies


def _first_ok(folder, replies):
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
        and validate(log["arguments"], replies[0]["ticket"], 1)
        and log["text"] == text_for(replies, log["arguments"])
    )


def receipt(folder, replies, params):
    # A racing second request cannot gain eligibility while reserving its slot.
    ready = _first_ok(folder, replies)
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
        text = text_for(replies, args) if ok else DENIED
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
