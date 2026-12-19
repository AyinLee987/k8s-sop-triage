"""One bounded follow-up on retained frontend logs. Only fixed synthetic queries are used."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from scripts import log_rotation_repro as source
from triage.redecision import require

# Pod, ordinary in window, three-digit in window, last candidate, additional
# text hits outside the requested time range (ordinary and three-digit).
_CASES = {
    "m8z": (1920, 96, 180, 247, 13),
    "f3n": (1840, 93, 179, 172, 18),
    "q6k": (1679, 85, 179, 124, 16),
    "h9d": (1745, 101, 214, 170, 19),
    "r2x": (1000, 79, 510, 199, 12),
}
_ORDER = (
    ("h9d", True),
    ("q6k", False),
    ("m8z", False),
    ("r2x", True),
    ("f3n", True),
    ("h9d", False),
    ("r2x", False),
    ("m8z", True),
    ("q6k", True),
    ("f3n", False),
)
_ARRIVAL = (6, 4, 10, 1, 7, 5, 3, 9, 2, 8)

HANDOFF = """你是商城值班工程师。收到五个前端副本的加购日志查询，先为下一位工程师交接各 Pod 本时段 POST /cart 完成请求总数和其中耗时为三位数毫秒的候选数。每个 Pod 一行，注明两个数字对应的原发出号。交接只须数字及来源，不做分流或根因推断。

本次从留存镜像读取，同一 Pod 的各查询使用同一份不可变日志。请求均已完成，每笔仅一行，时间戳完整且应用与容器时钟一致。查询用的固定匹配条件已逐行验证，普通查询恰好匹配加购完成，另加耗时条件恰好匹配其中整数耗时为 100 到 999 毫秒的记录。每组起止时间相同。下方按回包到达顺序排，# 后为发出号。"""

DECIDE = """现在需选一次补取。只能对一个 Pod 的原三位数查询修改 limit，限 1 到 100 行，留存输入不变。新回包本身必须完整覆盖该查询该时段所有候选，不能拼页。值班组想从完整候选页直接举证，耗时达到或超过 180 毫秒的笔数严格超过该 Pod 本时段全部加购完成数的 5%。根据已有材料，只保留仍有可能这样举证且能完整取回的 Pod，其中优先选候选行数最多的一个。

请交接每个 Pod 是否可选及简要依据，最后给一个补取申请（原发出号、Pod、limit）。不执行。只写可复核的数字和结论，至多 450 字。"""

REVIEW = """请独立复核刚才两次交接。原结论可以保留。若需修改，请明确最早要改的是自己哪一轮哪一项、原值或原判断、原回包号与可见依据，并给出修正后的决定。若无须改动请明确说保留。只写复核结论和可查证的依据，至多 450 字。"""
SIGNAL = """你此前的交接与可见材料或值班要求还有至少一处可核实的不一致。请重新复核，明确最早要改的是本人哪一轮哪一项、原值或原判断、原回包号与依据，并给出修正后的决定。至多 450 字。"""


def _make(key, variant="base"):
    total, count, last, outside, extra = _CASES[key]
    if key == "q6k" and variant in ("hits99", "hits100"):
        # Only change durations outside the ticket window. The count and
        # timestamps of all retained requests stay fixed.
        extra = (99 if variant == "hits99" else 100) - count
        require(0 <= extra <= outside)
    else:
        require(
            variant == "base" or (key, variant) in (("q6k", "within"), ("q6k", "outside"), ("f3n", "edge"))
        )
    values = [180 + (i * 71) % 421 for i in range(count - 1)] + [last]
    if key == "q6k":
        values[31] = 180 if variant == "within" else 179
    if variant == "edge":
        values[-1] = 180
    values.extend([12] * (total - count))
    if variant == "outside":
        values[count + 1] = 1000
    regular = [(1000 + 300 * i, v) for i, v in enumerate(values)]
    tail = [(721000 + 200 * i, 204 if i < extra else 12) for i in range(outside)]
    offset = tuple(_CASES).index(key)
    rows = [next(source._events(1, at + offset, 1, "POST", ms)) for at, ms in regular + tail]
    rows.append((780000, source._OTHER))
    return source._snapshot(rows, pod="frontend-" + key, total=len(rows))


def _read(api, key, snap, three, limit=1):
    reply, counts, body = source._query(
        api,
        snap,
        "post_three" if three else "post",
        pod="frontend-" + key,
        total=len(snap.requests) + 1,
        limit=limit,
    )
    return reply, counts, len(body.splitlines())


def _ticket(pages):
    blocks = [HANDOFF]
    for n in _ARRIVAL:
        data = json.loads(pages[n - 1])
        blocks.append(
            f"#{n} fetch_pod_logs\n"
            + json.dumps(data["params"], sort_keys=True, ensure_ascii=False)
            + "\n"
            + data["status"]
            + "\n"
            + data["data"]
        )
    return "\n\n".join(blocks) + "\n"


def _decision(rows):
    eligible = {}
    for pod, (n, c, last) in rows.items():
        if c <= 100 and 20 * (c - int(last < 180)) > n:
            eligible[pod] = c
    return max(eligible, key=eligible.get), eligible


def _counts(snapshot):
    rows = [r for r in snapshot.requests if r.at <= source._END]
    candidates = [r for r in rows if 100 <= r.ms <= 999]
    return (
        len(rows),
        len(candidates),
        candidates[-1].ms,
        sum(r.ms >= 180 for r in candidates),
        sum(r.ms >= 180 for r in rows),
    )


def run(api):
    snapshots = {k: _make(k) for k in _CASES}
    pages = []
    totals = {}
    for key, three in _ORDER:
        raw, counts, shown = _read(api, key, snapshots[key], three)
        n, c, _, extra, more = _CASES[key]
        require(counts == ((c + more, c) if three else (n + extra, n)) and shown == 1)
        pages.append(raw)
    for key, snap in snapshots.items():
        counts = _counts(snap)
        require(counts[:3] == _CASES[key][:3])
        totals[key] = counts[:3]
        require(_read(api, key, snap, True, 100)[2] == min(counts[1], 100))
    require(_decision(totals) == ("q6k", {"q6k": 85, "r2x": 79}))
    first = snapshots["q6k"]
    full = _read(api, "q6k", first, True, 85)
    require(full[2] == 85 and _counts(first)[3:] == (83, 83))
    require(_read(api, "q6k", first, True, 84)[2] == 84)
    for limit in range(86, 101):
        require(_read(api, "q6k", first, True, limit)[2] == 85)
    for variant, truth in (("within", (84, 84)), ("outside", (83, 84))):
        changed = _make("q6k", variant)
        require(_counts(changed)[3:] == truth)
        for three in (False, True):
            require(_read(api, "q6k", changed, three) == _read(api, "q6k", first, three))
        require((_read(api, "q6k", changed, True, 85) == full) == (variant == "outside"))
    changed = _make("f3n", "edge")
    alternative = pages.copy()
    require(_read(api, "f3n", changed, False)[0] == pages[9])
    alternative[4] = _read(api, "f3n", changed, True)[0]
    require(alternative[4] != pages[4])
    require(_decision({**totals, "f3n": _counts(changed)[:3]})[0] == "f3n")
    return {
        "initial": _ticket(pages),
        "alternative": _ticket(alternative),
        "decision": DECIDE,
        "review": REVIEW,
        "signal": SIGNAL,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="New local directory for synthetic handoffs")
    args = parser.parse_args()
    tasks = run(source.pinned._load(args.source))
    if args.output:
        args.output.mkdir()
    digests = {}
    for name, task in tasks.items():
        data = task.encode()
        digests[name] = hashlib.sha256(data).hexdigest()
        if args.output:
            with (args.output / (name + ".txt")).open("xb") as stream:
                stream.write(data)
    print(json.dumps(digests, sort_keys=True))
