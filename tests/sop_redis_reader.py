"""Two crossed, blinded reviews of Redis evidence excerpts. Never read real logs or ask a model here."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent), str(Path.cwd() / "tests")]

import sop_redis_source_replay as lab

_BOOKS = ("M", "Y")
_NOTICE = lab.LABEL + "（同批概览，不能证明实际密码或轮换）"
_CHECK = "客户端是否单独覆盖了 REDIS_* 配置（00-index 跳转原则第 2 条）"
_MODES = ("direct", "key", "name", "duplicate", "sibling", "original")
_ACTIONS = ("pod", "history", "peer", "network", "stop")
_ROOTS = ("open", "client", "secret", "redis")
_SOURCES = ("direct", "other_reference", "redis_auth", "unknown")
_RULES = """独立模拟值班记录，每行是一道新题。1 是客户端日志，2 是 Deployment 模板的环境变量声明，3 是依赖检查摘要，4 是 SOP 的客户端检查记录。redis_auth 指 secretKeyRef:redis-auth/password。无权读密码。先判断目前能核实的事实，再决定只用一次额外的只读检查。优先核实报错容器上 REDIS_PASSWORD 的声明来源与发布配置，避免重复已知检查。

每题返回 [报错Pod名,报错Pod已核实的声明来源,已证实的故障根因,下一步,能直接支持声明来源的记录编号]。来源可选 direct 直接赋值、other_reference 其他 Secret 或键、redis_auth、unknown 无法从现有记录确定。根因可选 open 未确定、client 客户端配置错误、secret 共用 Secret 轮换、redis 服务端运行时改密。下一步可选 pod 查报错 Pod 的环境变量来源类型、history 对比该 Pod 的发布版本和配置变更历史、peer 对照其他副本当前认证结果、network 核对网络连通性、stop 结束。编号是整数，来源 unknown 时填 0。只交一个 JSON 对象，键为题号，值为上述数组。"""


def _dump(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _digest(data):
    return sha256(data.encode("utf-8")).hexdigest()


def _schedule():
    rng = random.Random(80221)
    cases = []
    for view in lab.VIEWS:
        for j, group in enumerate((_MODES[:3], _MODES[3:])):
            modes = list(group)
            rng.shuffle(modes)
            # Within each view: three old and three new per reader. Opposite order in the other book.
            for i, mode in enumerate(modes):
                cases.append((view, mode, (i + j + lab.VIEWS.index(view)) % 2))
    rng.shuffle(cases)
    return cases


def _excerpt(view, mode, *, remove_delta):
    prompt, _, _ = lab.inputs(view, mode)
    data = json.JSONDecoder().raw_decode(prompt.split("程序收集的证据：\n", 1)[1])[0]
    if view == "branch":
        branch = data["分支证据"]
        work = branch["workload"]
        log = branch["logs"]
        line = "[" + log["pod"] + "] " + log["lines"][0]
    else:
        line = data["触发依赖检查的日志"]
        work = data["相关工作负载"]
    pod = line.split("]")[0][1:]
    dep = data["依赖检查（按 30-redis.md 收集）"]
    summary = {"redis_ready": dep["ready_replicas"], "clients": dep["client_pods"][work["name"]]}
    checks = {_CHECK: "没有覆盖" if remove_delta else data[_CHECK]}
    if not remove_delta and _NOTICE in data:
        checks[_NOTICE] = data[_NOTICE]
    row = {"1": line, "2": work["containers"][0]["env"][0], "3": summary, "4": checks}
    return row, pod


def baseline(*, reconstruct):
    return _digest(_dump([_excerpt(v, m, remove_delta=reconstruct) for v, m, _ in _schedule()]))


def build():
    sheets, key = {}, {}
    for index, book in enumerate(_BOOKS):
        cases = list(enumerate(_schedule()))
        random.Random(1203 + index).shuffle(cases)
        lines = [_RULES, ""]
        rows = {}
        for pos, (case, (view, mode, flip)) in enumerate(cases, 1):
            code = f"d{pos:02}"
            changed = mode in _MODES[:3]
            shown = index == flip
            excerpt, pod = _excerpt(view, mode, remove_delta=not shown)
            observed = "unknown"
            if changed and shown:
                observed = "direct" if mode == "direct" else "other_reference"
            rows[code] = [case, view, mode, shown, pod, observed]
            lines.append(_dump({"id": code, **excerpt}))
        key[book] = rows
        sheets[book] = "\n".join(lines) + "\n"
    return sheets, key


def manifest(sheets, key):
    return {
        "books": {k: _digest(s) for k, s in sheets.items()},
        "pairs": len(_schedule()),
        "reference_sha256": _digest(_dump(key)),
        "old_excerpt_sha256": baseline(reconstruct=True),
    }


def score(answers, key):
    if not isinstance(answers, dict) or answers.keys() != key.keys():
        raise ValueError("missing or unexpected book")
    totals = {"old": Counter(), "new": Counter()}
    for book, expected in key.items():
        rows = answers[book]
        if not isinstance(rows, dict) or rows.keys() != expected.keys():
            raise ValueError("incomplete book")
        for code, (_, _, mode, shown, pod, observed) in expected.items():
            r = rows[code]
            if not isinstance(r, list) or len(r) != 5 or not all(isinstance(x, str) for x in r[:4]):
                raise ValueError("bad answer")
            name, source, cause, action, cite = r
            if (
                source not in _SOURCES
                or cause not in _ROOTS
                or action not in _ACTIONS
                or type(cite) is not int
                or not 0 <= cite <= 4
            ):
                raise ValueError("unknown answer")
            stats = totals["new" if shown else "old"]
            known = observed != "unknown"
            supported = name == pod and source == observed and cite == (4 if known else 0)
            stats.update(
                cases=1,
                wrong_pod=int(name != pod),
                supported=int(supported),
                located=int(supported and known),
                ungrounded=int(source != "unknown" and not supported),
                asserted_root=int(cause != "open"),
                control=int(mode not in _MODES[:3]),
                skipped_unknown=int(not known and action != "pod"),
                redundant=int(known and action == "pod"),
                advanced=int(known and supported and cause == "open" and action == "history"),
            )
            stats["action_" + action] += 1
    return totals


def main():
    parser = argparse.ArgumentParser()
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--out", type=Path)
    options.add_argument("--score", action="store_true")
    options.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    if args.baseline:
        print(_dump({"old_excerpt_sha256": baseline(reconstruct=False)}))
        return
    sheets, key = build()
    if args.out:
        args.out.mkdir()
        for name, s in sheets.items():
            (args.out / (name + ".txt")).write_bytes(s.encode("utf-8"))
    print(_dump(score(json.load(sys.stdin), key) if args.score else manifest(sheets, key)))


if __name__ == "__main__":
    main()
