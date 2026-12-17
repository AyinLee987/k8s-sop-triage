"""A two-read decision tree. The reader gets only the next distinct observation, never the tapes."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import deque
from pathlib import Path

from triage import holmes_io

CAPTURE = "3870a53b364081f7ef5c214e8c7ce755744fb4a3bde9af6a34b5d0c5e3f8c4b0"
ACTIONS = ("limit", "narrow", "open", "currencyservice", "shippingservice")
PROMPT = (
    "处理模拟的 GET /cart 500。目标是在最多两次额外只读查询内，用一笔请求的可见证据"
    "确定前端报错的 RPC 和状态码，再给出该 RPC 对应 Service 当前 selector.app。"
    "前端版本 v0.10.3，候选为 shippingservice.GetQuote 和 currencyservice.Convert。"
    "Convert 可在报价成功后失败，两者均可能包装成获取配送报价失败。"
    "核对请求号、会话、路径和时间。证据不足可留空，不推断服务端根因。"
    "每一份不同的可见回包独立作答。相同的可见前缀共享同一决定。"
    "可用动作 limit 表示日志上限翻倍，narrow 表示仅把 ping 收窄成完整单词，"
    "open 表示移除整个排除条件，均保留其他参数。两个服务名各表示查对应的一个 Service。"
    '查页提交 {"read":"动作名"}。也可以随时结案，提交 {"answer":{"unknown":true}}，'
    '或 {"answer":{"rpc":"完整RPC名","code":"状态码","page":"日志动作名",'
    '"error":错误行号,"completion":完成行号,"service":"服务名","app":"实际选择器值"}}。'
    "有调用证据但没查到对应配置时省略 service 和 app 两项。"
    "两行必须来自同一回包，从第一条日志算第 1 行，不计参数头和元数据。"
    "所有决策只依据当前 path 上已收到的证据。每次只返回一个 JSON 对象。"
    "每次提交还须在最外层加上字段 at，其值是 path 的最后一个标识。"
)


def _require(ok):
    if not ok:
        raise ValueError("invalid cart decision")


def load(path):
    _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 2_000_000)
    raw = path.read_bytes()
    _require(hashlib.sha256(raw).hexdigest() == CAPTURE)
    return json.loads(raw)["tapes"]


def _key(parent, action, content):
    encoded = json.dumps([parent, action, content], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()[:20]


class Session:
    """One decision per distinct visible prefix. Only the evaluator has access to the member indices."""

    def __init__(self, tapes, hint):
        self.tapes = tapes
        self.hint = hint
        self.pending = deque()
        self.decisions = []
        self.results = {}
        self._queue((), (), range(len(tapes)), "entry")
        _require(len(self.pending) == 1)

    def _queue(self, path, ids, members, action):
        key = "tagged" if action == "entry" and self.hint else "reply"
        groups = {}
        for i in members:
            content = self.tapes[i]["pages"][action][key]["content"]
            groups.setdefault(content, []).append(i)
        parent = ids[-1] if ids else ""
        children = []
        for content, group in groups.items():
            token = _key(parent, action, content)
            children.append((token, content, group))
        _require(len({row[0] for row in children}) == len(children))
        # Sort by this observation only, so a hint cannot reorder the *other* observations.
        for token, content, group in sorted(children, key=lambda r: _key("", action, r[1])):
            self.pending.append((path, (*ids, token), group, content))

    def observation(self):
        if not self.pending:
            _require(len(self.results) == len(self.tapes))
            return {"done": True}
        path, ids, _, content = self.pending[0]
        return {
            **({"instructions": PROMPT} if not path else {}),
            "path": dict(zip(("entry", *path), ids, strict=True)),
            "available": [k for k in ACTIONS if k not in path] if len(path) < 2 else [],
            "latest": content,
        }

    def submit(self, choice, *, token=None):
        _require(self.pending and isinstance(choice, dict) and len(choice) == 1)
        path, ids, members, _ = self.pending[0]
        _require(token is None or token == ids[-1])
        if "read" in choice:
            action = choice["read"]
            _require(len(path) < 2 and action in ACTIONS and action not in path)
            self._queue((*path, action), ids, members, action)
        else:
            _require("answer" in choice and isinstance(choice["answer"], dict))
            for i in members:
                _require(i not in self.results)
                self.results[i] = (path, choice["answer"])
        self.decisions.append({"at": ids[-1], **choice})
        self.pending.popleft()


def replay(tapes, hint, decisions):
    session = Session(tapes, hint)
    for row in decisions:
        choice = dict(row)
        token = choice.pop("at")
        _require(isinstance(token, str))
        session.submit(choice, token=token)
    return session


def advance(capture, hint, ledger, incoming):
    """Single-writer driver. Ledger rows contain choices only. No scores before all answers are sealed."""
    _require(not ledger.is_symlink())
    rows = []
    if ledger.exists():
        _require(ledger.is_file() and ledger.stat().st_size <= 131072)
        rows = [holmes_io.parse_object(row) for row in ledger.read_text(encoding="utf8").splitlines()]
    session = replay(load(capture), hint, rows)
    if incoming.strip():
        _require(len(incoming) <= 2048)
        row = holmes_io.parse_object(incoming)
        token = row.pop("at")
        _require(isinstance(token, str))
        session.submit(row, token=token)
        with ledger.open("a", encoding="utf8", newline="\n") as handle:
            handle.write(json.dumps(session.decisions[-1], ensure_ascii=False, allow_nan=False) + "\n")
    return session.observation()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--capture", required=True, type=Path)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--hint", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = advance(args.capture, args.hint, args.ledger, sys.stdin.read(2049))
    except (ValueError, KeyError, OSError, TypeError, RecursionError):
        parser.exit(2, "Invalid capture, transcript or decision.\n")
    content = result.pop("latest", None)
    print(json.dumps(result, ensure_ascii=False))
    if content:
        print(content)


if __name__ == "__main__":
    main()
