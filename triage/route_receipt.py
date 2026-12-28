"""Three ordered route-count registrations using the isolated receipt protocol."""

import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def _protocol():
    path = Path(__file__).resolve().with_name("nested_receipt.py")
    spec = spec_from_file_location("_route_protocol", path)
    if spec is None or spec.loader is None:
        raise ImportError("missing receipt protocol")
    protocol = module_from_spec(spec)
    spec.loader.exec_module(protocol)
    return protocol


try:
    _reader = _protocol()
except (ImportError, OSError):
    if __name__ == "__main__":
        sys.exit("Receipt reader unavailable.")
    raise

TICKET = _reader.TICKET
DENIED = _reader.DENIED
MAX_REASON = 500
FIELDS = ("view", "add")
REQUIRED = ("issued", "ticket", *FIELDS, "reason")
MARKS = ("none", "view", "add", "both")
TOOL = _reader.TOOL
TOOL["description"] = (
    "按每屏指示依次登记三次。issued 填本屏序号，ticket 填本屏凭据。"
    "reason 填简短单行依据（最多 500 字）。错误也占次数，前一步未成功不能继续。"
)
TOOL["inputSchema"] = {
    "type": "object",
    "properties": {
        "issued": {"type": "integer", "enum": [1, 2, 3]},
        "ticket": {"type": "string", "pattern": f"^{TICKET}$"},
        **{key: {"type": "integer", "minimum": -1} for key in FIELDS},
        "reason": {"type": "string", "minLength": 1, "maxLength": MAX_REASON},
        "first": {"type": "integer", "enum": [0, 1, 2]},
        "field": {"type": "string", "enum": list(MARKS)},
    },
    "required": list(REQUIRED),
    "additionalProperties": False,
}


def validate(args, ticket, number):
    """Validate form only. Do not compare the attribution to earlier answers."""
    if not (
        type(number) is int
        and number in (1, 2, 3)
        and _reader._ticket(ticket)
        and isinstance(args, dict)
        and set(REQUIRED) <= args.keys() <= set(REQUIRED) | {"first", "field"}
        and type(args["issued"]) is int
        and args["issued"] == number
        and args["ticket"] == ticket
        and all(type(args[key]) is int and args[key] >= -1 for key in FIELDS)
        and isinstance(args["reason"], str)
        and 0 < len(args["reason"]) <= MAX_REASON
        and args["reason"].strip()
        and args["reason"].splitlines() == [args["reason"]]
    ):
        return False
    first, field = args.get("first", 0), args.get("field", "none")
    if type(first) is not int or field not in MARKS:
        return False
    if number < 3:
        return first == 0 and field == "none"
    if not {"first", "field"} <= args.keys():
        return False
    if first == 0:
        return field == "none" and args["view"] == args["add"] == -1
    return first in (1, 2) and field != "none"


def valid_replies(replies):
    return (
        isinstance(replies, list)
        and len(replies) == 3
        and all(
            isinstance(row, dict)
            and set(row) == {"ticket", "text"}
            and _reader._ticket(row["ticket"])
            and isinstance(row["text"], str)
            and row["text"].strip()
            for row in replies
        )
        and len({row["ticket"] for row in replies}) == 3
    )


def _load(folder):
    replies = json.loads((folder / "replies.json").read_text(encoding="utf8"))
    if not valid_replies(replies):
        raise ValueError("invalid receipt input")
    return replies


def _valid_log(folder, n, row):
    try:
        log = json.loads((folder / f"{n}.json").read_text(encoding="utf8"))
    except (OSError, ValueError, RecursionError):
        return False
    return (
        isinstance(log, dict)
        and set(log) == {"issued", "ok", "text", "arguments"}
        and type(log["issued"]) is int
        and log["issued"] == n
        and log["ok"] is True
        and log["text"] == row["text"]
        and validate(log["arguments"], row["ticket"], n)
    )


def receipt(folder, replies, params):
    # Check the entire prefix before reserving a slot, including after a restart.
    names = {path.name for path in folder.glob("[0-9]*.json")}
    issued = len(names) + 1
    ready = (
        issued <= 3
        and names == {f"{i}.json" for i in range(1, issued)}
        and valid_replies(replies)
        and all(_valid_log(folder, i, replies[i - 1]) for i in range(1, issued))
    )
    while True:
        try:
            stream = (folder / f"{issued}.json").open("x", encoding="utf8")
            break
        except FileExistsError:
            ready = False
            issued += 1
    with stream:
        args = params.get("arguments")
        ok = (
            ready
            and params.get("name") == "receipt"
            and validate(args, replies[issued - 1]["ticket"], issued)
        )
        text = replies[issued - 1]["text"] if ok else DENIED
        json.dump(
            {
                "issued": issued,
                "ok": ok,
                "text": text,
                "arguments": args if isinstance(args, dict) else {},
            },
            stream,
        )
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


_reader._load = _load
_reader.receipt = receipt
respond = _reader.respond
main = _reader.main

if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except (IndexError, OSError, ValueError, RecursionError):
        sys.exit("Receipt reader unavailable.")
