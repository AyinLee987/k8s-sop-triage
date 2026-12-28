"""Two sealed handoff receipts using an isolated copy of the stdio protocol."""

import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

FIELDS = ("server", "remainder")
OPTIONS = ("转交", "不转", "续查")


def _protocol():
    # Load only the sibling script, even under -I -B -S. Leave sys.modules alone.
    path = Path(__file__).resolve().with_name("nested_receipt.py")
    spec = spec_from_file_location("_majority_protocol", path)
    if spec is None or spec.loader is None:
        raise ImportError("missing receipt protocol")
    protocol = module_from_spec(spec)
    spec.loader.exec_module(protocol)
    protocol.FIELDS = FIELDS
    protocol.OPTIONS = OPTIONS
    protocol.TOOL["description"] = (
        "依次登记第 1 屏和第 2 屏的交班意见。issued 填本屏序号，ticket 填本屏凭据。"
        "server 填服务端意见，remainder 填其余耗时意见。"
        "共两次登记机会，错误也占次数，前一步未成功不能继续。"
    )
    schema = protocol.TOOL["inputSchema"]
    schema["required"] = ["issued", "ticket", *FIELDS]
    schema["properties"] = {
        "issued": schema["properties"]["issued"],
        "ticket": schema["properties"]["ticket"],
        **{field: {"type": "string", "enum": list(OPTIONS)} for field in FIELDS},
    }
    return protocol


try:
    _reader = _protocol()
except (ImportError, OSError):
    if __name__ == "__main__":
        sys.exit("Receipt reader unavailable.")
    raise

TOOL = _reader.TOOL
TICKET = _reader.TICKET
DENIED = _reader.DENIED
validate = _reader.validate
receipt = _reader.receipt
respond = _reader.respond
main = _reader.main

if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except (IndexError, OSError, ValueError, RecursionError):
        sys.exit("Receipt reader unavailable.")
