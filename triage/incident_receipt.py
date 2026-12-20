"""A private publication receipt for one receiver invocation. No claims about diagnosis correctness."""

from __future__ import annotations

import re
import stat
from pathlib import Path

from triage.holmes_io import read_payload, read_response
from triage.reviewer import digest

_STATUS = {
    "exists": "发现已有复核目录。未验证它与本次记录的对应关系，请勿沿用。",
    "skipped": "本次未生成复核材料。请检查诊断是否完整。",
    "failed": "本次离线复核未能发布。请检查本机输出目录和接收器日志。",
    "unverified": "无法核对本次记录和复核材料。请从原始记录重新核查。",
}
_TITLE = "# 离线复核回执\n\n"
_READY = (
    "已核对本次调查记录与[复核首页](review/local/overview.md)。\n\n"
    "先按调用编号和可见轮次核对证据。材料已生成不代表诊断正确。"
)
_ABSTAIN = "\n\n本次暂缓提出修订。先核查记录完整性和最终回答。"


def _plain(path: Path):
    # Check each directory before descending, including junctions on Windows.
    attributes = getattr(path.lstat(), "st_file_attributes", 0)
    if path.is_symlink() or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("unexpected link")
    return path


def pages_digest(local: Path, ticket: str, entry: dict) -> str:
    if not isinstance(ticket, str) or not re.fullmatch(r"[a-f0-9]{32}", ticket):
        raise ValueError("invalid local ticket")
    overview = read_payload(_plain(local) / "overview.md").decode("utf8")
    review = read_payload(_plain(local / ticket) / "review.md").decode("utf8")
    link = f"[查看完整复核]({ticket}/review.md)"
    if not review.strip() or overview.splitlines().count(link) != 1:
        raise ValueError("missing local pages")
    return digest([ticket, entry["record_digest"], entry["state"], overview, review])


def _published(folder: Path, expected: dict):
    source = read_response(_plain(folder) / "incident.json")
    source_digest = digest(source)
    if source_digest != digest(expected):
        raise ValueError("different incident")
    local = _plain(_plain(folder / "review") / "local")
    index = read_response(local / "index.json")
    (ticket,) = index
    entry = index[ticket]
    summary = read_response(local / "summary.json")
    if (
        not isinstance(entry, dict)
        or entry.get("source") != "incident.json"
        or entry.get("record_digest") != source_digest
        or entry.get("state") not in ("abstain", "review", "no_flags")
        or type(summary.get("runs")) is not int
        or summary["runs"] != 1
        or summary.get("states") != {entry["state"]: 1}
        or type(summary["states"][entry["state"]]) is not int
        or entry.get("pages_digest") != pages_digest(local, ticket, entry)
    ):
        raise ValueError("mismatched publication")
    return _READY + (_ABSTAIN if entry["state"] == "abstain" else "")


def markdown(folder: Path, expected: dict, outcome: str) -> str:
    """Only issue the link for a checked, newly published pair of local pages."""
    if outcome == "published":
        try:
            body = _published(folder, expected)
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            body = _STATUS["unverified"]
    else:
        body = _STATUS.get(outcome, _STATUS["unverified"]) if type(outcome) is str else _STATUS["unverified"]
    return _TITLE + body + "\n"
