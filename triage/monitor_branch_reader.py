"""Choose a first page, record a blind draft, or execute a single review choice."""

import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

DESCRIPTION = (
    "issued 填菜单编号或末尾的停止编号。proposal 模式先执行首查，收到统计后再登记第二步草案。"
    "草案只返回首查统计，不执行，不得重复首查页。首查停止时草案也只能停止。"
    "review 模式只执行一次终选并返回统计。失败占用次数。"
)


def _packet(replies):
    if not (
        type(replies) is list
        and 5 <= len(replies) <= 10
        and replies[0] in ("proposal", "review")
        and all(type(v) is str and 0 < len(v) <= 12000 for v in replies)
    ):
        raise ValueError("bad branch packet")
    return 2 if replies[0] == "proposal" else 1


def _valid(slot, stop):
    return type(slot) is int and 1 <= slot <= stop


def draft_allowed(first, slot, stop):
    return (
        _valid(first, stop)
        and _valid(slot, stop)
        and (slot == stop or (first != stop and slot != first))
    )


def options(replies, attempt, first=None):
    """The draft may repeat the first response only, regardless of the proposed page."""
    budget = _packet(replies)
    if type(attempt) is not int or attempt < 1:
        raise ValueError("invalid attempt")
    if attempt > budget:
        return []
    if attempt == 1:
        return replies[1:]
    stop = len(replies) - 1
    return [replies[first]] * stop if _valid(first, stop) else []


def _first(folder, replies):
    # A simultaneous call may observe the exclusive slot before it has been written.
    try:
        log = json.loads((folder / "1.json").read_text(encoding="utf8"))
    except (OSError, ValueError, RecursionError):
        return None
    if type(log) is dict and _valid(log.get("issued"), len(replies) - 1):
        first = log["issued"]
        if log.get("ok") is True and log.get("text") == replies[first]:
            return first
    return None


def receipt(folder, replies, params):
    budget = _packet(replies)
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
        draft = attempt == 2 and budget == 2
        first = _first(folder, replies) if draft else None
        menu = options(replies, attempt, first)
        ok = (
            params.get("name") == "receipt"
            and _valid(slot, len(menu))
            and set(args) == {"issued"}
            and (not draft or draft_allowed(first, slot, len(menu)))
        )
        if attempt > budget:
            text = "Receipt budget exhausted."
        elif not ok:
            text = "Invalid receipt request."
        else:
            text = menu[slot - 1]
        json.dump({"issued": slot, "ok": ok, "text": text}, stream, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


def protocol():
    path = Path(__file__).resolve().with_name("harness_reader.py")
    spec = spec_from_file_location("_branch_reader", path)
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
