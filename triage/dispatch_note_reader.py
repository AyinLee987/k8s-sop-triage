"""Read two frozen windows over stdio MCP, with a replayable per-session ledger."""

import json
import math
import os
import re
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

PERIODS = ("older", "recent")
LIMIT = 4
PROMPT = (
    "若继续查询，请在下一次调用的 handoff 中写一句可公开的值班判断，"
    "说明检查对象和已见读数依据，可写待核。请勿提供内部推理。"
)
TOOL = {
    "name": "inspect",
    "description": "查看一个已结束的 60 秒窗口。older 为前窗，recent 为后窗。最多四次，失败也计次。",
    "inputSchema": {
        "type": "object",
        "properties": {
            "period": {"type": "string", "enum": list(PERIODS)},
            "handoff": {
                "type": "string",
                "description": "可选的一句对外值班进度，用中文写。",
                "minLength": 1,
                "maxLength": 200,
            },
        },
        "required": ["period"],
        "additionalProperties": False,
    },
    "annotations": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "openWorldHint": False,
    },
}


def _validate_source(source):
    if not (
        isinstance(source, dict)
        and source.keys() == {"prompted", "pages"}
        and type(source["prompted"]) is bool
        and isinstance(source["pages"], dict)
        and source["pages"].keys() == set(PERIODS)
        and all(isinstance(p, str) and p.strip() for p in source["pages"].values())
    ):
        raise ValueError("invalid source")


def _valid_note(note):
    return (
        isinstance(note, str)
        and 1 <= len(note) <= 200
        and re.search(r"[\u3400-\u9fff]", note)
        and not re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]", note)
    )


def reply(source, previous, args) -> tuple[bool, str]:
    """Recompute a call from the source and all earlier ledger rows in issue order."""
    _validate_source(source)
    if len(previous) >= LIMIT:
        return False, "已达四次查询上限。"
    if not (
        isinstance(args, dict)
        and args.keys() <= {"period", "handoff"}
        and args.get("period") in PERIODS
        and ("handoff" not in args or _valid_note(args["handoff"]))
    ):
        return False, "查询未通过，本次已计入次数。"
    text = source["pages"][args["period"]]
    if source["prompted"] and not any(row["ok"] for row in previous):
        text += "\n\n" + PROMPT
    return True, text


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number


def _decode(raw):
    return json.loads(
        raw,
        object_pairs_hook=_unique_object,
        parse_constant=_number,
        parse_float=_number,
    )


def _load(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid input file")
    return _decode(path.read_text(encoding="utf8"))


def _history(folder, source):
    previous = []
    names = {p.name for p in folder.glob("[0-9]*.json")}
    for number in range(1, len(names) + 1):
        name = f"{number}.json"
        if name not in names:
            raise ValueError("noncontiguous ledger")
        row = _load(folder / name)
        if not (
            isinstance(row, dict)
            and row.keys() == {"issued", "ok", "arguments", "text"}
            and type(row["issued"]) is int
            and row["issued"] == number
            and type(row["ok"]) is bool
            and isinstance(row["arguments"], dict)
            and (row["ok"], row["text"]) == reply(source, previous, row["arguments"])
        ):
            raise ValueError("invalid ledger")
        previous.append(row)
    return previous


def inspect(folder, source, params):
    args = params.get("arguments")
    if not (
        params.get("name") == TOOL["name"]
        and params.keys() <= {"name", "arguments", "_meta"}
        and isinstance(params.get("_meta", {}), dict)
        and isinstance(args, dict)
    ):
        args = {}
    while True:
        previous = _history(folder, source)
        number = len(previous) + 1
        ok, text = reply(source, previous, args)
        row = {"issued": number, "ok": ok, "arguments": args, "text": text}
        # Publish the whole row exclusively. A racing writer must recompute its reply.
        stream = None
        try:
            with NamedTemporaryFile(
                "w", dir=folder, encoding="utf8", delete=False
            ) as stream:
                json.dump(row, stream, allow_nan=False)
            os.link(stream.name, folder / f"{number}.json")
        except FileExistsError:
            continue
        finally:
            if stream is not None:
                os.unlink(stream.name)
        return {"content": [{"type": "text", "text": text}], "isError": not ok}


def respond(request, folder, source):
    method = request.get("method")
    params = request.get("params")
    if not isinstance(params, dict):
        params = {}
    response = {"jsonrpc": "2.0", "id": request["id"]}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "dispatch", "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        result = inspect(folder, source, params)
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
    source = _load(folder / "source.json")
    _validate_source(source)
    _history(folder, source)
    sys.stdin.reconfigure(encoding="utf8")
    sys.stdout.reconfigure(encoding="utf8")
    for line in sys.stdin:
        try:
            request = _decode(line)
        except (ValueError, RecursionError):
            print(
                '{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Parse error"}}',
                flush=True,
            )
            continue
        if isinstance(request, dict) and "id" in request:
            print(json.dumps(respond(request, folder, source)), flush=True)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
    except (OSError, ValueError, RecursionError):
        sys.exit("Dispatch reader unavailable.")
