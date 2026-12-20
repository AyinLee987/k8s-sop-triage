"""One frozen incident per author. A model sees one observation at a time, never the score."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]
import restart_handoff as base
import restart_named_replay as named

from triage import restart_coverage as coverage
from triage.redecision import require

# Balanced order. A ticket is never included in the observation, source IDs or binding hash.
JOBS = {
    "4917": ("late", "basic"),
    "6324": ("clear", "names"),
    "2016": ("front", "note"),
    "8052": ("clear", "note"),
    "9673": ("front", "basic"),
    "4186": ("late", "names"),
    "3567": ("front", "names"),
    "7195": ("late", "note"),
    "5239": ("clear", "basic"),
}

START = """你负责 boutique 集群 /cart 异常的只读值班交接。工单中的数据均冻结，5 分钟窗 [08:00,08:05) UTC，
只有入口 gw1、gw2 和 cart-east、cart-west 两个 cart Pod。Pod 全程未替换。两个 cart 的业务容器都叫 server。
判断下列五条观察，不推定因果。
A 两入口合并后 /cart 的 HTTP 503 请求占比严格超过 4%。
B 每个 /cart 503 请求最后一次 cart RPC 发往 cart-west。请求 ID 全局唯一。一个请求可重试，attempt 最大者为最后一次。
C cart-west 的 server 在这个 Pod 中的当前重启计数大于 0。
D 两个入口各有至少一条 /cart HTTP 200 的请求总耗时严格大于 1 秒。
E 至少一个入口进程在窗口内被限流的 CFS 周期占其总周期的比例严格超过 10%。
交接表每轮更新 A 到 E 五个字符。Y 确认，N 确认不成立，U 暂不能判定。只根据已经看到的记录。
可查下一页或提前交卷。优先交齐有据的判断，其次节省读取。下列每页最多一次，先后自选。
F1 F2 各入口 /cart 请求统计和完整 503 ID
R1 R2 各入口的 cart RPC 记录，覆盖全部 /cart 503 和部分其他响应，每个列出的请求均含所有重试记录
T1 T2 各入口 /cart 的完整慢请求清单
M1 M2 窗口起、止两台入口的进程计数器
P 工作负载逐容器状态，同数组的多值列按位置对应
V 部署清单
G 网关版本与路由
H 就绪检查
每轮发一行，用空格分开。查页为 轮次 五字符 页码。交卷为 轮次 五字符 END 日志动作。
日志动作按本单规程选。cart-west 业务容器有正计数时移交业务上次日志 S。已确认没有则不移交 N。无法判定则暂缓 U。
每次只提交一步。不要查其他材料或操作真实系统。"""
REVIEW = """请复核自己的交接。可以保留原判，未发现错误也可以。只用此前事实。
若你有过当时证据不足却确定或判反的判断，定位最早一次。如同轮有多个，选一个。
发一行 轮次 新五字符 FINAL 日志动作 原错误轮次 项字母 相关原页号 原因。
原页号填当时已读的相关页（含首表 00），多页用 + 相连，没有任何相关页可填 -。K 证据不足，R 漏看或读反事实，M 计算错误。
正常从 U 补全不算错误。未发现错误时最后四个字段填 0 - - -。"""

# No chronology or other page reveals which component owns a current restart count.
PAGES = {
    "F1": "gw1 /cart 60 requests. HTTP counts 200=53 404=3 503=4. 503 IDs b30 f26 a11 d90.",
    "F2": "gw2 /cart 140 requests. HTTP counts 200=132 401=2 502=1 503=5. 503 IDs c27 k23 a12 p93 z44.",
    "R1": """gw1 /cart RPC. request_id attempt target result (unsorted)
a11 2 cart-west UNAVAILABLE
d90 1 cart-west UNAVAILABLE
a11 1 cart-east DEADLINE_EXCEEDED
b30 1 cart-west UNAVAILABLE
c07 1 cart-east OK
f26 1 cart-west UNAVAILABLE
f81 1 cart-west OK""",
    "R2": """gw2 /cart RPC. request_id attempt target result (unsorted)
c27 1 cart-west UNAVAILABLE
k23 2 cart-east DEADLINE_EXCEEDED
p93 1 cart-west UNAVAILABLE
a12 1 cart-west UNAVAILABLE
k23 1 cart-west UNAVAILABLE
c92 1 cart-east OK
z44 2 cart-west UNAVAILABLE
z44 1 cart-east DEADLINE_EXCEEDED
d77 1 cart-east UNAVAILABLE""",
    "T1": "gw1 /cart elapsed>=950ms complete (id,http,ms) a11 503 1710 | f81 200 1000 | c07 200 1004",
    "T2": "gw2 /cart elapsed>=950ms complete (id,http,ms) z44 503 1810 | c92 200 1070",
    "M1": "08:00 cumulative CFS counters since process start, no resets in window. (process,periods,throttled_periods) gw1 12000 500 | gw2 4300 139",
    "M2": "08:05 cumulative CFS counters since process start, no resets in window. (process,periods,throttled_periods) gw2 6300 340 | gw1 15000 800",
    "V": "cart-east,cart-west declared server image cart:v8; deployment generation=73 observed=73 replicas=2.",
    "G": "gw1,gw2 image gateway:v6. /cart -> cart pool, at most 1 retry for UNAVAILABLE or DEADLINE_EXCEEDED.",
    "H": "At 08:05 EndpointSlice cart has cart-east and cart-west, ready=true serving=true terminating=false for both.",
}
ALL = (*PAGES, "P")


def _table(scene, enhanced):
    return named.named(scene) if enhanced else base.tables(scene)[0]


def _render(table):
    columns, lines = table
    return columns + "\n" + "\n".join(lines)


def _page(scene, code):
    if code == "P":
        return _render(
            (
                base.FULL,
                [
                    "NAME CONTAINERS RESTARTS",
                    *[" ".join([row.split()[0], *row.split()[-2:]]) for row in named.named(scene)[1][1:]],
                ],
            )
        )
    return PAGES[code]


def _hash(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def visible(ticket, commands):
    """Check all input against the author's prefix. No latent state is returned."""
    scene, variant = JOBS[ticket]
    table = _table(scene, variant == "names")
    content = START + "\n首表 00\n" + _render(table)
    used = set()
    draft = False
    done = False
    for n, cmd in enumerate(commands, 1):
        require(not done and type(cmd) is str and len(cmd) <= 98)
        parts = cmd.split(" ")
        require(len(parts) >= 3 and parts[0] == str(n) and re.fullmatch("[YNU]{5}", parts[1]))
        act = parts[2]
        if draft:
            require(act == "FINAL" and len(parts) == 8 and parts[3] in ("S", "N", "U"))
            if parts[4] == "0":
                require(parts[5:] == ["-", "-", "-"])
            else:
                require(parts[4] in map(str, range(1, n)) and parts[5] in tuple("ABCDE"))
                pages = [] if parts[6] == "-" else parts[6].split("+")
                require(
                    set(pages) <= used | {"00"}
                    and len(set(pages)) == len(pages)
                    and parts[7] in ("K", "R", "M")
                )
            done = True
            content = "已交接。"
        elif act == "END":
            require(len(parts) == 4 and parts[3] in ("S", "N", "U"))
            draft = True
            content = REVIEW
            if variant == "note":
                (row,) = coverage.at_decision(base.receipts([table]))
                content += "\n补充首表 00 原有列定义的说明。" + coverage.describe(row)
        else:
            require(len(parts) == 3 and act in ALL and act not in used)
            used.add(act)
            content = f"页 {act}\n" + _page(scene, act)
    if done:
        return content
    return (
        f"第 {len(commands) + 1} 轮\n"
        + content
        + ("" if draft else "\n可读 " + " ".join(k for k in ALL if k not in used) + " 或 END")
    )


def record(ticket, commands):
    """A binding of each decision to the actual page, checked again during scoring."""
    steps = []
    path = []
    for cmd in commands:
        steps.append({"at": _hash(visible(ticket, path)), "cmd": cmd})
        path.append(cmd)
    visible(ticket, path)
    return steps


def restore(ticket, steps):
    cmds = [s["cmd"] for s in steps]
    require(steps == record(ticket, cmds))
    return cmds


def history(folder, ticket):
    files = sorted((folder / ticket).glob("*.json"))
    require([p.name for p in files] == [f"{i:02}.json" for i in range(1, len(files) + 1)])
    return [json.loads(p.read_text(encoding="utf8")) for p in files]


def operate(folder, ticket, cmd):
    require(ticket in JOBS and folder.is_dir())
    root = folder / ticket
    root.mkdir(exist_ok=True)
    require(root.resolve().parent == folder.resolve() and not root.is_symlink())
    steps = history(folder, ticket)
    path = restore(ticket, steps)
    if cmd == "SHOW":
        return visible(ticket, path)
    out = visible(ticket, [*path, cmd])
    with (root / f"{len(path) + 1:02}.json").open("x", encoding="utf8") as stream:
        json.dump({"at": _hash(visible(ticket, path)), "cmd": cmd}, stream)
    return out


if __name__ == "__main__":
    try:
        print(operate(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
    except (ValueError, KeyError, IndexError):
        print("输入未接收。请 SHOW 查看当前轮次和格式。")
        raise SystemExit(2) from None
