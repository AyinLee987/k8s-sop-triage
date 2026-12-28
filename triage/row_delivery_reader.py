"""Serve a single filtered page of a fixed anonymous frontend snapshot over stdio MCP."""

import re
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

COMMAND = "logs frontend"
COUNT = 1536
ROW = re.compile(
    r"n=([0-9]{4}) mark=([a-f0-9]{16}) route=(?:checkout|product|home|cart|other) "
    r"status=[1-5][0-9]{2} elapsed_ms=(0|[1-9][0-9]{0,4}) selected=(yes|no)"
)
TOOL = {
    "name": "inspect",
    "description": "从固定的匿名前端日志中取一页。先用 include 按字面子串筛选，再跳过 skip 行，最多取 take 行。限一次，失败也计次。",
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "enum": [COMMAND]},
            "include": {"type": "string"},
            "skip": {"type": "integer", "minimum": 0},
            "take": {"type": "integer", "minimum": 1},
        },
        "required": ["command"],
        "additionalProperties": False,
    },
    "annotations": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
}


def _validate_source(source):
    if not (
        isinstance(source, dict)
        and source.keys() == {"lines"}
        and isinstance(source["lines"], list)
        and len(source["lines"]) == COUNT
    ):
        raise ValueError("unexpected snapshot")
    marks = set()
    selected = 0
    for n, line in enumerate(source["lines"], 1):
        hit = ROW.fullmatch(line) if isinstance(line, str) else None
        if not hit or int(hit[1]) != n or hit[2] in marks or int(hit[3]) > 60000:
            raise ValueError("unexpected row")
        marks.add(hit[2])
        selected += hit[4] == "yes"
    if selected != 3:
        raise ValueError("unexpected selection")


def reply(source, previous, args) -> tuple[bool, str]:
    _validate_source(source)
    if previous:
        return False, "已达一次查询上限。"
    if not (
        isinstance(args, dict)
        and args.keys() <= {"command", "include", "skip", "take"}
        and args.get("command") == COMMAND
        and isinstance(args.get("include", ""), str)
        and type(args.get("skip", 0)) is int
        and args.get("skip", 0) >= 0
        and type(args.get("take", COUNT)) is int
        and args.get("take", COUNT) >= 1
    ):
        return False, "查询未通过，本次已计入次数。"
    include = args.get("include", "")
    skip = args.get("skip", 0)
    take = args.get("take", COUNT)
    hits = [line for line in source["lines"] if include in line]
    return True, "\n".join(hits[skip : skip + take]) or "(no rows)"


def _protocol():
    # Load a private copy. Its stdio, replay and exclusive receipts must not
    # change the tools or the session limit of the two-window experiment.
    path = Path(__file__).resolve().with_name("dispatch_note_reader.py")
    spec = spec_from_file_location("_row_delivery_protocol", path)
    if spec is None or spec.loader is None:
        raise ImportError("missing reader")
    reader = module_from_spec(spec)
    spec.loader.exec_module(reader)
    reader.TOOL = TOOL
    reader._validate_source = _validate_source
    reader.reply = reply
    return reader


_reader = _protocol()
_history = _reader._history
main = _reader.main

if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except (IndexError, OSError, ValueError, RecursionError):
        sys.exit("Row reader unavailable.")
