"""Local navigation into the archived log calls of a completed investigation."""

from __future__ import annotations

from triage import log_bundle, log_status_guide, retained_requests

TAIL = 10
CAP = 4096


def _require(ok):
    if not ok:
        raise ValueError("invalid log guide")


def _references(source, screen):
    selected = set(screen.indexes)
    _require(len(selected) == len(screen.indexes) <= 2 * TAIL and not selected & source.first)
    first = source.first
    used = set()
    paired = set()
    groups = []
    for item in source.requests:
        if not item.error:
            continue
        page = item.page
        done = {(page, i) for i in item.done}
        errors = {(page, i) for i in item.error}
        extra = selected & (done | errors)
        if not extra:
            continue
        _require(item.number not in paired)
        proof = []
        for positions in (done, errors):
            if visible := positions & first:
                proof.append(min(visible))
            else:
                _require(len(positions & extra) == 1)
                proof.extend(positions & extra)
        _require(not used & extra and set(proof) - first == extra)
        used.update(extra)
        paired.add(item.number)
        groups.append(("pair", tuple(sorted(proof))))
    # Unpaired rows are navigation only. Never classify a request by examining
    # adjacency or the text of the reduced screen.
    groups.extend(("line", (key,)) for key in sorted(selected - used))
    return groups


def locate(raw, *, include_status=True):
    """Return a text-free local guide and a separate memory-only tuple for terminal lookup."""
    try:
        rows, bodies, requests = retained_requests.inspect(raw)
        source = log_bundle.prepare(bodies, requests, TAIL, cap=CAP)
        screen = log_bundle.choose(source, scope="all", schedule="sparse")
        _require(type(include_status) is bool)
        _require(len(screen.extract(bodies).encode("utf8")) == screen.bytes <= CAP)
        references = _references(source, screen)
        supplement = log_status_guide.supplement(raw, rows, source, screen) if include_status else None
        extra, size = len(screen.indexes), screen.bytes
        if supplement:
            point, size, detail = supplement
            _require(point not in source.first and point not in screen.indexes)
            references.append(("status", (point,)))
            extra += 1
            _require(
                extra <= 2 * TAIL and size == screen.bytes + source.cost(point) - int(not screen.indexes) <= CAP
            )
        if not references:
            return None
        entries = []
        pointers = []
        for kind, coords in references:
            page = coords[0][0]
            _require(0 <= page < len(rows) and all(p == page and 0 <= i < rows[p]["shown"] for p, i in coords))
            entries.append(
                {
                    "kind": kind,
                    "call": rows[page]["call"],
                    "visible_from": rows[page]["visible_from"],
                    "lines": [i + 1 for _, i in coords],
                    "first": [i + 1 for p, i in coords if (p, i) in source.first],
                }
            )
            if kind == "status":
                entries[-1].update(detail)
            pointers.append(tuple(source.lines[p][i] for p, i in coords))
        note = {
            "version": 2 if supplement else 1,
            "tail": TAIL,
            "bytes": size,
            "extra": extra,
            "entries": entries,
        }
        return note, tuple(pointers)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return None


def inspect(raw):
    result = locate(raw)
    return result[0] if result is not None else None


def markdown(note):
    rows = [
        "## 从原回包核对日志",
        "",
        (
            f"假设各页先读末尾 {TAIL} 行，额外选出 {note['extra']} 行，含引用共 {note['bytes']:,} 字节。"
            "原调用号和正文行号从 1 开始。每组只关联同一原页，单行不能证明请求配对。"
        ),
        "",
        "| 条目 | 内容 | 原调用 | 可见轮次 | 正文行号 | 其中首屏已有 |",
        "| ---: | --- | ---: | ---: | --- | --- |",
    ]

    def numbers(values):
        return "、".join(map(str, values)) or "—"

    for i, entry in enumerate(note["entries"], 1):
        label = "同请求错误与 5xx" if entry["kind"] == "pair" else "单行"
        if entry["kind"] == "status":
            code = "500" if entry["measure"] == "http_500" else "5xx"
            label = f"排除项 {entry['claim']} · 仅 HTTP {code} 完成行"
        rows.append(
            f"| {i} | {label} | {entry['call']} | {entry['visible_from']} | {numbers(entry['lines'])} | {numbers(entry['first'])} |"
        )
    if note["version"] == 2:
        rows.extend(["", "错误行单独超过 4 KiB。仅完成行可核对状态码，不能证明同一请求的错误配对或故障原因。"])
    return "\n".join(rows) + "\n"


def instructions(note, ticket):
    """Give local readers an example with an existing entry. No archive path in the command."""
    if type(ticket) is not str or len(ticket) != 32 or any(c not in "0123456789abcdef" for c in ticket):
        raise ValueError("invalid local log ticket")
    return markdown(note) + (
        "\n仅在本机交互终端查看。请先将 `$source` 设为原调查文件或目录，"
        "`$review` 设为本次输出目录。以下命令打开条目 1，可替换成上表中的其他条目号。"
        "终端滚屏可能保留原文。\n\n"
        "~~~powershell\n"
        f'python -B -I -S scripts/log_excerpt_view.py "$source" --batch "$review" --ticket {ticket} --entry 1\n'
        "~~~\n"
    )
