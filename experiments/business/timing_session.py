"""One offline Charge investigation over JSON lines. The player receives only the pipe."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from triage.holmes_io import parse_object, read_response

from . import timing
from . import timing_coach as coach
from .timing_pairs import NAMES, PAGES

VERSION = "charge-review-v1"
LIMIT = 4096
PROMPT = (
    "本次模拟支付可能正常，也可能在一个或两个不同位置等待。各段串行。"
    "长至少为 180 毫秒，短至多为 80 毫秒。除增加的等待外，其余时间合计至多 80 毫秒。"
    "client_total 包含发起前、RPC 和返回后。RPC 包含服务端计时和未覆盖时间。"
    "service_total 包含进入处理前、handler 和处理后。rpc_residual 仅表示未覆盖时间，不能断定网络故障。"
    "使用 read 查一页，客户端和服务端都查过才可查 residual。每页限读一次。"
    "必须先交一次 draft，再交一次 submit。中间可以继续查。"
    "locations 是所有等待位置的列表，正常用空列表，证据不足用 null。"
    "若收到 hint，remaining 表示仍可能的解释数量，next_page 是建议补查的页面。"
)


def _line(data):
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def _proposal(values):
    if values is None:
        return None
    if (
        type(values) is not list
        or len(values) > 2
        or any(type(v) is not str or v not in NAMES for v in values)
        or len(values) != len(set(values))
    ):
        raise ValueError("invalid locations")
    return "+".join(k for k in NAMES if k in values) or "normal"


def check_task(ticket, task):
    if type(ticket) is not str or not re.fullmatch("[a-f0-9]{32}", ticket):
        raise ValueError("bad ticket")
    if type(task) is not dict or set(task) != set(PAGES):
        raise ValueError("unexpected pages")
    for name, keys in PAGES.items():
        page = task[name]
        if (
            type(page) is not dict
            or set(page) != set(keys)
            or any(type(v) is not str or v not in ("short", "long", "uncertain") for v in page.values())
        ):
            raise ValueError("unexpected fields")


class Session:
    """Driver-side state. Do not pass this object, task files or local logs to the player."""

    def __init__(self, ticket, task, advice, limit):
        check_task(ticket, task)
        if type(advice) is not bool or type(limit) is not int or not 0 <= limit <= 3:
            raise ValueError("bad session options")
        self.ticket = ticket
        self.task = task
        self.advice = advice
        self.limit = limit
        self.receipts = [(ticket, "initial", task["initial"])]
        self.draft = self.final = None
        self.done = False

    def start(self):
        return {
            "version": VERSION,
            "prompt": PROMPT,
            "budget": self.limit,
            "choices": list(NAMES),
            "initial": self.task["initial"],
            "requests": [
                *({"op": "read", "page": name} for name in ("client", "server", "residual")),
                {"op": "draft", "locations": ["<choice>"]},
                {"op": "submit", "locations": ["<choice>"]},
            ],
        }

    def header(self):
        # A digest over even the unqueried pages would reveal information to
        # the player via enumeration. It belongs exclusively in the private log.
        return {
            "version": VERSION,
            "ticket": self.ticket,
            "advice": self.advice,
            "limit": self.limit,
            "binding": timing._digest([self.ticket, self.task, self.start()]),
        }

    def step(self, req):
        if self.done or type(req) is not dict:
            raise ValueError("invalid transition")
        op = req.get("op")
        if op == "read" and set(req) == {"op", "page"}:
            page = req["page"]
            allowed = coach.available({name for _, name, _ in self.receipts})
            if len(self.receipts) > self.limit or page not in allowed:
                raise ValueError("page unavailable")
            data = self.task[page]
            self.receipts.append((self.ticket, page, data))
            return {"page": page, "bands": data}
        if set(req) != {"op", "locations"}:
            raise ValueError("unknown request")
        proposal = _proposal(req["locations"])
        info = coach.review(self.ticket, self.receipts, proposal)
        if op == "draft" and self.draft is None:
            self.draft = (proposal, info)
            if self.advice:
                hint = info.hint()
                if len(self.receipts) > self.limit:
                    hint["next_page"] = None
                return {"received": True, "hint": hint}
            return {"received": True}
        if op == "submit" and self.draft is not None:
            self.final = (proposal, info)
            self.done = True
            return {"received": True}
        raise ValueError("expected one draft followed by one submission")


def _roots(run, attempts):
    if run.is_symlink() or (run / "tasks").is_symlink() or not (run / "tasks").is_dir():
        raise ValueError("missing run")
    if attempts.is_symlink() or attempts.resolve().is_relative_to(run.resolve()):
        raise ValueError("use a separate attempts directory")


def play(run, ticket, attempts, incoming, outgoing, *, advice=False, limit=3):
    """Use binary input/output streams. Only the trusted driver can access the files."""
    _roots(run, attempts)
    if type(ticket) is not str or not re.fullmatch("[a-f0-9]{32}", ticket):
        raise ValueError("invalid ticket")
    task = read_response(run / "tasks" / (ticket + ".json"))
    session = Session(ticket, task, advice, limit)
    attempts.mkdir(parents=True, exist_ok=True)

    def emit(data):
        outgoing.write(_line(data))
        outgoing.flush()

    with (attempts / (ticket + ".jsonl")).open("xb") as log:
        log.write(_line(session.header()))
        log.flush()
        emit(session.start())
        while not session.done:
            line = incoming.readline(LIMIT + 1)
            try:
                if len(line) > LIMIT or not line.endswith(b"\n"):
                    raise ValueError("invalid framing")
                req = parse_object(line.decode("utf8"))
                reply = session.step(req)
            except (RecursionError, ValueError):
                # A malformed attempt remains unfinished, never silently retried.
                emit({"error": "invalid_request"})
                return
            log.write(_line({"request": req, "reply": reply}))
            log.flush()
            emit(reply)


def replay(ticket, task, path, *, advice, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32768:
        raise ValueError("expected a bounded session log")
    payload = path.read_bytes()
    lines = payload.splitlines(keepends=True)
    if not 3 <= len(lines) <= limit + 3:
        raise ValueError("invalid log length")
    session = Session(ticket, task, advice, limit)
    if _line(session.header()) != lines[0]:
        raise ValueError("session controls changed")
    for line in lines[1:]:
        row = parse_object(line)
        request = row.get("request")
        reply = session.step(request)
        if _line({"request": request, "reply": reply}) != line:
            raise ValueError("transcript differs from replay")
    if not session.done:
        raise ValueError("missing final answer")
    return session


def score(run, attempts, *, advice=False, limit=3):
    from .timing_drafts import freeze
    from .timing_pairs import outcome

    _roots(run, attempts)
    if not attempts.is_dir() or type(advice) is not bool or type(limit) is not int or not 0 <= limit <= 3:
        raise ValueError("invalid session controls")

    def inspect(ticket, initial, query):
        path = attempts / (ticket + ".jsonl")
        if not path.is_symlink() and not path.exists():
            return None
        # Only the offline auditor can inspect all the pages to verify the
        # transcript's binding. This callback never runs in the player process.
        task = {p: initial if p == "initial" else query(p) for p in PAGES}
        try:
            return replay(ticket, task, path, advice=advice, limit=limit)
        except (OSError, RecursionError, ValueError):
            return False

    sessions, summary, targets = freeze(run, inspect)
    allowed = {name + ".jsonl" for name in sessions}
    if any(p.name not in allowed for p in attempts.iterdir()):
        raise ValueError("unexpected attempt files")
    totals = dict.fromkeys(
        (
            "missing",
            "invalid",
            "valid",
            "before_exact",
            "after_exact",
            "gained",
            "lost",
            "before_supported_exact",
            "after_supported_exact",
            "queries",
            "after_draft_queries",
        ),
        0,
    )
    details = {}
    for key, session in sessions.items():
        if not isinstance(session, Session):
            reason = "missing" if session is None else "invalid"
            totals[reason] += 1
            details[key] = {"status": reason}
            continue
        totals["valid"] += 1
        row = {"status": "valid"}
        for name, (proposal, check) in (("before", session.draft), ("after", session.final)):
            state = outcome(proposal, targets[key])
            row[name] = {"outcome": state, "check": check.hint()}
            totals[name + "_exact"] += int(state == "exact")
            totals[name + "_supported_exact"] += int(state == "exact" and check.status == "supported")
        before = row["before"]["outcome"] == "exact"
        after = row["after"]["outcome"] == "exact"
        totals["gained"] += int(after and not before)
        totals["lost"] += int(before and not after)
        row["queries"] = len(session.receipts) - 1
        row["after_draft_queries"] = len(session.receipts) - session.draft[1].submitted_at
        totals["queries"] += row["queries"]
        totals["after_draft_queries"] += row["after_draft_queries"]
        details[key] = row
    return {
        "version": VERSION,
        "advice": advice,
        "limit": limit,
        "tasks": summary["tasks"],
        "totals": totals,
        "results": details,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    player = modes.add_parser("play")
    player.add_argument("ticket")
    grader = modes.add_parser("score")
    grader.add_argument("--out", type=Path, required=True)
    for cmd in (player, grader):
        cmd.add_argument("--run", type=Path, required=True)
        cmd.add_argument("--attempts", type=Path, required=True)
        cmd.add_argument("--advice", action="store_true")
        cmd.add_argument("--limit", type=int, choices=range(4), default=3)
    args = parser.parse_args()
    if args.mode == "play":
        play(
            args.run,
            args.ticket,
            args.attempts,
            sys.stdin.buffer,
            sys.stdout.buffer,
            advice=args.advice,
            limit=args.limit,
        )
    else:
        result = score(args.run, args.attempts, advice=args.advice, limit=args.limit)
        with args.out.open("xb") as stream:
            stream.write(_line(result))
        print(json.dumps(result["totals"]))


if __name__ == "__main__":
    main()
