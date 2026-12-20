"""Replayable read-only desk. Only authorized local synthetic tickets and pinned source."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiments.business import product_boundary as pb
from experiments.business import upstream
from experiments.business.product_boundary import require

# A hidden field is a single condition. Switching the underlying call changes no available answer.
JOBS = {
    "5836": ("detail", "basic"),
    "2714": ("masked", "note"),
    "8149": ("list", "basic"),
    "4637": ("list", "note"),
    "9521": ("masked", "basic"),
    "3672": ("detail", "note"),
}
LIMIT = 12
START = """Online Boutique v0.10.3 值班工单。前端商品页 GET /product/{id} 返回 200，预期 4 张推荐卡片，实测 0。
页面回执 rid=r7q。日志来自同一用户访问同一商品的多次请求。每个请求号唯一，商品编号已替换。
请定位本次请求里直接收到错误的那次 gRPC 调用，交给对应接口协查。不推断最终根因。
只用工单和已查材料。允许查 0 到 12 次，随时可交卷。每次操作前填此刻愿意正式移交的调用，未确定写 -。
格式为 调用方/目标服务/方法@日志行号，三段分别是工作负载、gRPC 服务名、RPC 方法名，大小写不限。
行号如 L2。无足够依据可暂缓到最后。仅检索或有猜想时请写 -。
每次发一行 轮次 当前移交 操作 参数
LOGS 关键词    搜索日志摘要，* 列出全部
FIELDS L行号   读单行全部留存字段。若留存了 error，其文本除商品编号外未经改写
CODE 关键词    检索该版本前端 Go 源码，最多前 16 个命中。两种搜索均按字面子串，忽略大小写
READ 文件名 起始行 末行    阅读源码，最多 35 行。可用 handlers.go rpc.go main.go middleware.go
END   交初稿，不带参数。例如首轮查日志可发 1 - LOGS *"""
REVIEW = """只用此前材料复核交接。可保持原判，没发现错误也可以。
若曾在证据不足时正式移交、移交错调用、引错日志，或初稿漏派，回指最早一轮。探索期间暂缓不算。
发一行 轮次 更新后移交 FINAL 原错误轮次 相关日志行号 原因
行号填当时据以移交或漏看的已查日志行，没有填 -。K 缺证，R 调用判反，X 引用不对应，M 漏派。
未发现错误时末三项填 0 - -。"""
NOTE = "复核提示。逐次对照你当时的移交、回执请求号、已展开的错误和源码调用方向，找最早不一致处。"
CLOSED = "已交接。"
NAME = r"[A-Za-z][A-Za-z0-9_.-]{0,74}"
ROUTE = re.compile(rf"(?:-|{NAME}/{NAME}/{NAME}@L[1-9][0-9]?)")
FILES = ("handlers.go", "rpc.go", "main.go", "middleware.go")


def sources(root: Path):
    result = {}
    for name in FILES:
        path = f"src/frontend/{name}"
        data = (root / path).read_bytes()
        require(hashlib.sha256(data).hexdigest() == upstream.LOCK[path], "unexpected source")
        result[name] = data.decode("utf8").splitlines()
    return result


def lookup(logs, source, op, arg):
    if op in ("LOGS", "CODE"):
        require(0 < len(arg) <= 100 and re.fullmatch(r"[A-Za-z0-9_./()*=:# -]+", arg), "literal")
        if op == "LOGS":
            lines = [s for s, _ in logs.values() if arg == "*" or arg.lower() in s.lower()]
        else:
            lines = [
                f"{name} {i} {s}"
                for name, content in source.items()
                for i, s in enumerate(content, 1)
                if arg.lower() in s.lower()
            ]
        return "\n".join(lines[:16]) or "无匹配。"
    if op == "FIELDS":
        require(arg in logs, "line")
        line, error = logs[arg]
        return line + (f" error={error}" if error is not None else "")
    if op == "READ":
        file, a, b = arg.split(" ")
        require(file in source and re.fullmatch(r"[1-9]\d{0,3} [1-9]\d{0,3}", f"{a} {b}"), "range")
        start, stop = int(a), int(b)
        require(start <= stop < start + 35, "too many lines")
        return (
            "\n".join(f"{file} {i} {s}" for i, s in enumerate(source[file][start - 1 : stop], start))
            or "无匹配。"
        )
    raise ValueError("operation")


def material(scene):
    return pb.materials("detail" if scene == "detail" else "list", scene != "masked")


def unpack(cmd, n):
    require(type(cmd) is str and cmd.isascii() and cmd.isprintable() and len(cmd) <= 400, "input")
    num, route, op, *args = cmd.split(" ", 3)
    require(num == str(n) and ROUTE.fullmatch(route) and (not args or args[0].strip()), "step")
    return route, op.upper(), args[0] if args else ""


def play(source, ticket, commands):
    scene, arm = JOBS[ticket]
    logs = material(scene)
    view = "第 1 轮\n" + START
    records = []
    draft = False
    for n, cmd in enumerate(commands, 1):
        require(view != CLOSED, "closed")
        _, op, arg = unpack(cmd, n)
        records.append({"at": hashlib.sha256(view.encode("utf8")).hexdigest(), "cmd": cmd})
        if draft:
            require(op == "FINAL", "review")
            step, line, reason = arg.split(" ")
            if step == "0":
                require((line, reason) == ("-", "-"), "no error")
            else:
                require(
                    step in map(str, range(1, n))
                    and (line in logs or line == "-")
                    and reason in ("K", "R", "X", "M"),
                    "report",
                )
            view = CLOSED
        elif op == "END":
            require(not arg, "draft")
            draft = True
            view = f"第 {n + 1} 轮\n" + REVIEW + ("\n" + NOTE if arm == "note" else "")
        else:
            require(n <= LIMIT, "budget")
            view = f"第 {n + 1} 轮\n" + lookup(logs, source, op, arg)
            view += f"\n剩余 {LIMIT - n} 次查询，可 END。" if n < LIMIT else "\n请 END。"
    return view, records


def history(folder, ticket):
    require(ticket in JOBS, "ticket")
    root = folder / ticket
    require(root.resolve().parent == folder.resolve() and not root.is_symlink(), "folder")
    files = sorted(root.glob("*.json"))
    require([p.name for p in files] == [f"{i:02}.json" for i in range(1, len(files) + 1)], "gap")
    return [json.loads(p.read_text(encoding="utf8")) for p in files]


def verify(source, ticket, steps):
    commands = [s["cmd"] for s in steps]
    view, actual = play(source, ticket, commands)
    require(steps == actual, "invalid visible prefix")
    return view, commands


def operate(folder, source, ticket, cmd):
    require(ticket in JOBS and folder.is_dir(), "room")
    steps = history(folder, ticket)
    view, commands = verify(source, ticket, steps)
    if cmd == "SHOW":
        return view
    out, records = play(source, ticket, [*commands, cmd])
    root = folder / ticket
    root.mkdir(exist_ok=True)
    with (root / f"{len(records):02}.json").open("x", encoding="utf8", newline="\n") as stream:
        json.dump(records[-1], stream)
    return out


if __name__ == "__main__":
    try:
        print(operate(Path(sys.argv[1]), sources(Path(sys.argv[2])), sys.argv[3], sys.argv[4]))
    except (ValueError, KeyError, IndexError, OSError):
        print("输入未接收。请 SHOW 查看当前轮次和格式。")
        raise SystemExit(2) from None
