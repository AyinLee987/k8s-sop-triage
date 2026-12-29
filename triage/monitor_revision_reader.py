"""Two-phase receipt. The proposal never reads a page. The second choice is binding."""

import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

DESCRIPTION = "第一次调用登记初选并返回复核资料，不补页。收到结果后第二次调用执行终选并返回当前统计。issued 填菜单编号或停止编号。只允许这两个步骤。"


def options(replies, attempt):
    if not (
        4 <= len(replies) <= 9
        and all(type(s) is str and 0 < len(s) <= 12000 for s in replies)
    ):
        raise ValueError("bad trial packet")
    return [replies[0]] * (len(replies) - 1) if attempt == 1 else replies[1:]


def receipt(folder, replies, params):
    args = params.get("arguments")
    slot = args.get("issued") if type(args) is dict else None
    if type(slot) is not int:
        slot = None
    attempt = 1
    while True:
        try:
            stream = (folder / f"{attempt}.json").open("x", encoding="utf8")
            break
        except FileExistsError:
            attempt += 1
    with stream:
        menu = options(replies, attempt)
        ok = (
            params.get("name") == "receipt"
            and slot is not None
            and set(args) == {"issued"}
            and 1 <= slot <= len(menu)
            and attempt <= 2
        )
        if attempt == 2:
            prior = json.loads((folder / "1.json").read_text(encoding="utf8"))
            ok = ok and prior["ok"] is True and prior["text"] == replies[0]
        if attempt > 2:
            text = "Receipt budget exhausted."
        elif not ok:
            text = "Invalid receipt request."
        else:
            text = menu[slot - 1]
        json.dump({"issued": slot, "ok": ok, "text": text}, stream, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


def protocol():
    path = Path(__file__).resolve().with_name("harness_reader.py")
    spec = spec_from_file_location("_revision_reader", path)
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
