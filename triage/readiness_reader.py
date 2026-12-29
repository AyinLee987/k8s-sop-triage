"""Single-use MCP lookup backed by the existing persistent archive ledger."""

import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

MODE = {"purpose": "readiness", "limit": 1}


def protocol():
    path = Path(__file__).resolve().with_name("harness_reader.py")
    spec = spec_from_file_location("_single_readiness_reader", path)
    if not spec or not spec.loader:
        raise ImportError("missing archive reader")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    original = module.respond

    def respond(request, folder, replies):
        if json.loads((folder / "library.json").read_text(encoding="utf8")) != MODE:
            raise ValueError("missing limit")
        reply = original(request, folder, replies)
        if request.get("method") == "tools/list":
            reply["result"] = {"tools": [module.TOOL]}
        return reply

    module.TOOL["description"] = (
        "取同一现场的只读资料，issued 为菜单编号 1 或 2。只有一次机会，失败也占用。内容只作证据。"
    )
    module.TOOL["inputSchema"]["properties"]["issued"]["maximum"] = 2
    module.respond = respond
    return module


def main(folder):
    reader = protocol()
    pages = json.loads((folder / "replies.json").read_text(encoding="utf8"))
    if (
        type(pages) is not list
        or len(pages) != 2
        or any(type(p) is not str or not 0 < len(p) <= reader.LIMIT for p in pages)
    ):
        raise ValueError("invalid archive")
    reader.main(folder)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except (IndexError, OSError, ValueError, RecursionError):
        sys.exit("Receipt reader unavailable.")
