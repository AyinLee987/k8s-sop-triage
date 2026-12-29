"""Two archive expansions. Only release the current subset summary."""

import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

DESCRIPTION = "补回一张已压缩的前端日志页。issued 填菜单编号。返回补回至今所选各页后重算的当前证据统计。最多两次，可跳过，失败和重复也占一次。"


def options(replies, mask):
    n = len(replies).bit_length() - 1
    if not (0 <= n <= 7 and len(replies) == 1 << n and 0 <= mask < len(replies)):
        raise ValueError("invalid receipt grid")
    return [replies[mask | (1 << i)] for i in range(n)]


def receipt(folder, replies, params):
    args = params.get("arguments")
    issued = args.get("issued") if isinstance(args, dict) else None
    if type(issued) is not int:
        issued = None
    attempt = 1
    while True:
        try:
            stream = (folder / f"{attempt}.json").open("x", encoding="utf8")
            break
        except FileExistsError:
            attempt += 1
    with stream:
        mask = 0
        for n in range(1, min(3, attempt)):
            log = json.loads((folder / f"{n}.json").read_text(encoding="utf8"))
            if log["ok"]:
                mask |= 1 << (log["issued"] - 1)
        pages = options(replies, mask)
        valid = (
            issued is not None
            and 1 <= issued <= len(pages)
            and params.get("name") == "receipt"
            and set(args) == {"issued"}
        )
        ok = valid and attempt <= 2
        if attempt > 2:
            text = "Receipt budget exhausted."
        elif not valid:
            text = "Invalid receipt request."
        else:
            text = pages[issued - 1]
        json.dump(
            {"issued": issued, "text": text, "ok": ok}, stream, ensure_ascii=False
        )
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


def protocol():
    path = Path(__file__).resolve().with_name("harness_reader.py")
    spec = spec_from_file_location("_restore_reader", path)
    if not spec or not spec.loader:
        raise ImportError("missing protocol")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    module.receipt = receipt
    module.TOOL["description"] = DESCRIPTION
    return module


if __name__ == "__main__":
    try:
        root = Path(sys.argv[1])
        if (root / "library.json").exists():
            raise ValueError("wrong reader")
        protocol().main(root)
    except (IndexError, OSError, ValueError, RecursionError):
        sys.exit("Receipt reader unavailable.")
