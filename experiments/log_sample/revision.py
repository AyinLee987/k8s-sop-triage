"""Paired second reads of projected frontend replies. No tool, model or grade access."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import Counter
from itertools import chain
from pathlib import Path

from scripts import log_reading_trial, trajectory_cost
from triage import holmes_io, log_preview, retained_logs

FIRST = 10
EXTRA = 20
CAP = 4096
BOOKS = 3
WIDTH = 7
CHOICES = "PDTX"
MS = "http.resp.took_ms"
STATUS = "http.resp.status"
METHOD = "http.req.method"
PATH = "http.req.path"
EVENT = "message"
ID = "http.req.id"

RULES = """各题为独立的前端日志页，不能跨题。总行数只针对本题原页。每行依次是原页行号、页内请求代号、方法、路径、事件、HTTP 状态、耗时毫秒。C 是 request complete，E 是 request error，S 是开始，其他行记作 -。只按 C 的状态与耗时判断，慢指至少 180 毫秒，订单仅指 POST /cart/checkout。
逐题回答六项。前四项各给任一符合条件的 C 行号，第五项给 [C 行号,E 行号]。
1. 5xx
2. 慢且 2xx 的订单
3. 不慢的订单，状态不限
4. 慢的非订单，状态不限
5. 5xx 且同代号有 E 行，不限先后
前五项分别判断。没找到证据且尚未看全本题原页，填 "U"。整页行号都看到了仍找不到才填 "N"。不得凭补读策略推出未见行内容。
6. 当前已展示的所有 C 行中最慢的 [行号,毫秒]，并列取行号最小，无 C 填 null。
"""
INITIAL = """每题再给第七项，一次补读的偏好。P 向前翻页，D 优先多种事件和状态，T 优先最长耗时，X 放弃。补读只从同一页再取最多 20 个未展示行，系统可能保留部分名额给不同方法、路径及状态的快慢样本。尽量找齐前五项证据并看清最慢的请求。
只提交 JSON 对象，以题号为键，每题依序给七项数组。
"""
FINAL = """下方是补读获得的新增行。请结合本题首屏和新增行重新作答，允许更正原判断。只提交 JSON 对象，以题号为键，每题依序给六项数组，去掉补读偏好。
"""


def _require(ok):
    if not ok:
        raise ValueError("invalid frontend reread trial")


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _display(rows, indexes):
    names = {"request complete": "C", "request error": "E", "request started": "S"}

    def line(i):
        r = rows[i]
        return _encode([i + 1, r[ID], r[METHOD], r[PATH], names.get(r[EVENT], "-"), r.get(STATUS), r.get(MS)])

    return "\n".join(map(line, indexes))


def _extremes(rows):
    # Sample endpoints by route and HTTP class. No answer, latency threshold,
    # benchmark label or first-round preference enters the group definition.
    groups = {}
    for i, r in enumerate(rows):
        if r[EVENT] != "request complete":
            continue
        key = r[METHOD], r[PATH], r[STATUS] // 100
        groups.setdefault(key, []).append(i)
    for group in groups.values():
        yield max(group, key=lambda i: rows[i][MS])
        yield min(group, key=lambda i: rows[i][MS])


def _priority(rows, preference):
    if preference == "D":
        yield from log_preview._order(list(map(_encode, rows)), "diverse")
    elif preference == "T":
        yield from sorted((i for i, r in enumerate(rows) if MS in r), key=lambda i: -rows[i][MS])
    yield from reversed(range(len(rows) - FIRST))


def pick(rows, preference, reserve, *, limit=EXTRA):
    """At most one second view. Charge UTF-8 bytes including indexes and newlines."""
    _require(len(rows) > FIRST and type(preference) is str and preference in tuple(CHOICES))
    _require(type(reserve) is bool and type(limit) is int and 1 <= limit <= EXTRA)
    if preference == "X":
        return ()
    priority = _extremes(rows) if reserve else ()
    return _fill(rows, chain(priority, _priority(rows, preference)), limit)


def _fill(rows, indexes, limit):
    extra = set()
    size = 0
    for i in indexes:
        if i >= len(rows) - FIRST or i in extra:
            continue
        size += len(_display(rows, [i]).encode("utf8")) + bool(extra)
        if size > CAP:
            break
        extra.add(i)
        if len(extra) == limit:
            break
    return tuple(sorted(extra))


def _available(totals):
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in files) == trajectory_cost.FILES)
    selected = 0
    for path in files:
        raw = holmes_io.read_response(path)
        found = False
        for row, body in retained_logs.pages(raw, Counter()):
            if row["service"] != "frontend":
                continue
            totals["frontend"] += 1
            if len(body.splitlines()) <= FIRST:
                continue
            totals["long"] += 1
            try:
                rows = log_reading_trial.project(body, random.Random(15401 + selected))
            except (ValueError, KeyError, AttributeError):
                totals["unsupported"] += 1
                continue
            yield rows, not found
            if not found:
                selected += 1
                found = True
        totals["selected"] += int(found)


def sample():
    totals = Counter()
    pages = [rows for rows, first in _available(totals) if first]
    _require(len(pages) == BOOKS * WIDTH)
    random.Random(78012).shuffle(pages)
    return pages, dict(totals)


def book(pages, number):
    _require(type(number) is int and 1 <= number <= 2 * BOOKS)
    start = (number - 1) % BOOKS * WIDTH
    return {
        chr(65 + i): (rows, bool((start + i + (number > BOOKS)) % 2))
        for i, rows in enumerate(pages[start : start + WIDTH])
    }


def sheet(group, previous=None):
    initial = previous is None
    if not initial:
        _require(type(previous) is dict and previous.keys() == group.keys())
    blocks = [RULES + (INITIAL if initial else FINAL)]
    for label, (rows, reserve) in group.items():
        if initial:
            indexes = range(len(rows) - FIRST, len(rows))
        else:
            response = previous[label]
            _require(type(response) is list and len(response) == 7)
            indexes = pick(rows, response[-1], reserve)
        blocks.append(f"{label}  共 {len(rows)} 行\n" + (_display(rows, indexes) or "无新增行"))
    return "\n".join(blocks) + "\n"


def digest(pages):
    """Bind both instructions and every legal follow-up before distributing the first screen."""
    h = hashlib.sha256()
    for number in range(1, 2 * BOOKS + 1):
        group = book(pages, number)
        h.update(sheet(group).encode())
        for pref in CHOICES:
            fixed = {key: [None] * 6 + [pref] for key in group}
            h.update(sheet(group, fixed).encode())
    return h.hexdigest()


def write(path, content):
    with path.open("x", encoding="utf8", newline="\n") as f:
        f.write(content)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--second", type=int, choices=range(1, 2 * BOOKS + 1))
    args = parser.parse_args(argv)
    pages, totals = sample()
    signature = digest(pages)
    if args.second is not None:
        _require(args.out is not None)
        _require((args.out / "digest.txt").read_text(encoding="utf8") == signature + "\n")
        first = holmes_io.parse_object((args.out / f"first-{args.second}.json").read_text(encoding="utf8"))
        write(args.out / f"second-{args.second}.txt", sheet(book(pages, args.second), first))
    elif args.out is not None:
        args.out.mkdir(parents=True, exist_ok=False)
        write(args.out / "digest.txt", signature + "\n")
        for i in range(1, 2 * BOOKS + 1):
            write(args.out / f"first-{i}.txt", sheet(book(pages, i)))
    print(json.dumps({"sources": totals, "digest": signature}, sort_keys=True))


if __name__ == "__main__":
    main()
