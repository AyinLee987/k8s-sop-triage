"""A reversible, local representation of one log page, with row order intact.

The receiver can reconstruct every original line using only the displayed data.
A private size and digest reject corrupted or misrouted pages. Do not log the text.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256

from triage.holmes_io import parse_object
from triage.log_preview import ALARM, latency, log_signals

# Header also counts towards the in-context cost of a page.
INTRO = "日志表。每行以列组编号开头，数组按对应列名读取。竖线后为原文。顺序及重复行保留。"
LIMIT = 1 << 20
COLUMN = re.compile(r"[A-Za-z_@][A-Za-z0-9_.@-]{0,79}")


def _dump(obj, spaced=False):
    return json.dumps(
        obj, ensure_ascii=False, allow_nan=False, separators=(", ", ": ") if spaced else (",", ":")
    )


def _protected(record, raw):
    """Leave explicit error and latency details in their original labeled form."""
    status = record.get("http.resp.status")
    return (
        latency(record) >= 180
        or bool(record.get("error"))
        or (status is not None and (type(status) is not int or not 100 <= status < 400))
        or ALARM.search(raw)
        or log_signals(raw)
    )


def _read_row(line, protect):
    if not line.startswith("{") or not line.endswith("}"):
        return None
    try:
        item = parse_object(line)
        if not 1 <= len(item) <= 40 or not all(COLUMN.fullmatch(k) for k in item):
            return None
        if protect and _protected(item, line):
            return None
        for spaced in (False, True):
            if _dump(item, spaced) == line:
                return (tuple(item), spaced), list(item.values())
    except (ValueError, RecursionError):
        pass
    return None


def _expand(header, line):
    if line.startswith("|"):
        return line[1:]
    marker, _, data = line.partition(" ")
    if marker not in header:
        raise ValueError("unknown column group")
    spec = header[marker]
    cols = spec["columns"]
    values = json.loads(data)
    if type(values) is not list or len(values) != len(cols) or len(set(cols)) != len(cols):
        raise ValueError("column count mismatch")
    return _dump(dict(zip(cols, values, strict=True)), spec["spaced"])


@dataclass(frozen=True)
class Page:
    text: str = field(repr=False)
    grouped: int
    byte_count: int
    digest: str

    def restore(self):
        """Decode only pages returned by pack(). No raw content or external dictionary needed."""
        body = self.text
        if self.grouped:
            intro, header, *rows = self.text.split("\n")
            if intro != INTRO:
                raise ValueError("wrong log table")
            table = parse_object(header)
            if sum(not r.startswith("|") for r in rows) != self.grouped:
                raise ValueError("wrong row count")
            restored = []
            size = 0
            for row in rows:
                line = _expand(table, row)
                size += len(line.encode()) + bool(restored)
                if size > min(self.byte_count, LIMIT):
                    raise ValueError("oversized log table")
                restored.append(line)
            body = "\n".join(restored)
        raw = body.encode()
        if len(raw) != self.byte_count or sha256(raw).hexdigest() != self.digest:
            raise ValueError("log table did not round-trip")
        return body


def pack(body: str, *, protect: bool = True) -> Page:
    """Only use a shorter representation after a byte-for-byte round trip."""
    raw = body.encode()
    original = Page(body, 0, len(raw), sha256(raw).hexdigest())
    if len(raw) > LIMIT or "\n" not in body:
        return original
    lines = body.split("\n")
    indexed = [_read_row(line, protect) for line in lines]
    counts = Counter(row[0] for row in indexed if row)
    indexes = {key: str(index) for index, key in enumerate(k for k, n in counts.items() if n >= 3)}
    if not indexes:
        return original
    header = {idx: {"columns": columns, "spaced": spaced} for (columns, spaced), idx in indexes.items()}
    output = [INTRO, _dump(header)]
    grouped = 0
    for line, row in zip(lines, indexed, strict=True):
        if row and row[0] in indexes:
            output.append(indexes[row[0]] + " " + _dump(row[1]))
            grouped += 1
        else:
            output.append("|" + line)
    text = "\n".join(output)
    if len(text.encode()) >= len(raw):
        return original
    candidate = Page(text, grouped, len(raw), original.digest)
    if candidate.restore() != body:
        raise ValueError("log table failed verification")
    return candidate
