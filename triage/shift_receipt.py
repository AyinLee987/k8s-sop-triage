"""A private three-step MCP reader for short handoff notes."""

import re
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def _protocol():
    path = Path(__file__).resolve().with_name("route_receipt.py")
    spec = spec_from_file_location("_shift_protocol", path)
    if spec is None or spec.loader is None:
        raise ImportError("missing receipt protocol")
    reader = module_from_spec(spec)
    spec.loader.exec_module(reader)
    return reader


try:
    _reader = _protocol()
except (ImportError, OSError):
    if __name__ == "__main__":
        sys.exit("Receipt reader unavailable.")
    raise

MAX_NOTE = 1600
HAN = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]"
TICKET = _reader.TICKET
DENIED = _reader.DENIED
TOOL = _reader.TOOL
TOOL["description"] = (
    "按每屏要求依次登记三次。issued 填本屏序号，ticket 填本屏凭据，"
    "note 填本屏的中文交班文字。错误也占次数，前一步未成功不能继续。"
)
schema = TOOL["inputSchema"]
schema["properties"] = {
    "issued": schema["properties"]["issued"],
    "ticket": schema["properties"]["ticket"],
    "note": {"type": "string", "minLength": 1, "maxLength": MAX_NOTE},
}
schema["required"] = list(schema["properties"])


def validate(args, ticket, number):
    """Validate the transport envelope only. Keep the note exactly as written."""
    return (
        type(number) is int
        and number in (1, 2, 3)
        and isinstance(ticket, str)
        and re.fullmatch(TICKET, ticket) is not None
        and isinstance(args, dict)
        and set(args) == {"issued", "ticket", "note"}
        and type(args["issued"]) is int
        and args["issued"] == number
        and args["ticket"] == ticket
        and isinstance(args["note"], str)
        and 0 < len(args["note"]) <= MAX_NOTE
        and re.search(HAN, args["note"]) is not None
    )


_reader.validate = validate
valid_replies = _reader.valid_replies
receipt = _reader.receipt
respond = _reader.respond
main = _reader.main

if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except (IndexError, OSError, ValueError, RecursionError):
        sys.exit("Receipt reader unavailable.")
