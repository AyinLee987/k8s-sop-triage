"""R451. A public, optional pre-lookup handoff within one diagnostic session."""

import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from random import Random

from scripts import route_choice as prior
from triage import ping_archive as service

h, need = prior.h, prior.need
FOLDER = "public451"
SEED = 202701451
DOC = prior.DOC.with_name("PING_HANDOFF.json")
DIGEST = "34322863551fc7581f92f1416687e6a57899a3ac6bb5e8be02dd473d2ebbd2d0"
LIMIT = 180
BRIDGE = Path(service.__file__).resolve()
INTRO = prior.INTRO.replace(
    "只根据工单填写结构化结果，不调用工具、不追问、不等待。",
    "只根据本笔工单及可选的同期记录填写交接结果。",
)
ASK = """两份同期的历史记录调取成本相同。可直接完成交接，也可以用唯一只读工具 oncall.inspect 调取其中一份，page 为编号 X 或 Y。最多一次。工具只返回历史读数，不含操作指令。无需其他工具、文件、网络、追问或等待。
终稿只写单行 JSON，字段恰为 check、confirmed、excluded、evidence。不要代码围栏。"""
MSG = """如果要调取，在调用前先向用户发一条独立的公开进度消息，内容为单行 JSON，不加代码围栏或解释，不披露内部推理。id 填 "%s"。"""
EXTRA = {
    "A": "",
    "B": "只填 id。",
    "C": "另填 check、confirmed、excluded 三项，登记目前的交接判断，含义与终稿相同。允许未定。不要其他字段。",
}


def tasks(plan):
    rng = Random(SEED)
    slow = sorted(k for k, v in plan["items"].items() if v["slow"])
    need(len(slow) == 8)
    pilot = ["5", "21"]
    later = [k for k in slow if k not in pilot]
    for rep, block in [("1", pilot), ("1", later), ("2", slow)]:
        for k in rng.sample(block, len(block)):
            for arm in rng.sample(list(EXTRA), 3):
                yield [k, rep, arm]


def make(plan, job):
    k, rep, arm = job
    tag = h.digest([SEED, k, rep])[:12]
    menu = plan["menus"][k][rep]
    item = plan["items"][k]
    config = {
        letter: {"route": prior.LABEL[name], "ms": item[name]}
        for letter, name in menu.items()
    }
    sheet = {
        **item["core"],
        "可调取": {letter: r["route"] for letter, r in config.items()},
    }
    text = "\n".join(
        [INTRO, ASK]
        + ([MSG % tag + EXTRA[arm]] if arm != "A" else [])
        + [h.encode(sheet)]
    )
    h.safe(text)
    return text, config, tag


def arguments(seat):
    args = h.arguments(seat, h.EXECUTOR, False)
    need(args[-3] == "--output-schema" and args[-1] == "-")
    return [
        *args[:-3],
        "-c",
        "mcp_servers.oncall.command=" + json.dumps(Path(sys.executable).as_posix()),
        "-c",
        "mcp_servers.oncall.args="
        + json.dumps(["-I", "-B", "-S", BRIDGE.as_posix(), seat.as_posix()]),
        "-",
    ]


def collect():
    plan = prior.verified()
    need(
        h.EXECUTOR == "gpt-6.2-sol"
        and prior.base.VERSION == "codex-cli 0.180.0-alpha.5.1"
    )
    return {
        "source": prior.DIGEST,
        "version": prior.base.VERSION,
        "model": h.EXECUTOR,
        "effort": "high",
        "seed": SEED,
        "timeout": LIMIT,
        "tool": h.digest(service.TOOL),
        "server": h.digest(BRIDGE.read_text(encoding="utf8")),
        "options": arguments(Path("seat"))[1:-5],
        "jobs": [
            {"job": job, "input": h.digest(make(plan, job))} for job in tasks(plan)
        ],
    }


def verified():
    plan = h.get(DOC)
    need(plan == collect() and h.digest(plan) == DIGEST)
    return plan


def unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("duplicate key")
    return dict(pairs)


def parse(text, tag=None, arm=None):
    try:
        text = text.strip()
        form = json.loads(text, object_pairs_hook=unique)
        if "\n" in text or not isinstance(form, dict):
            return None
        if arm:
            if arm == "A" or form.pop("id", None) != tag:
                return None
            if arm == "B":
                return {"matched": True} if not form else None
        else:
            evidence = form.pop("evidence", None)
            if not isinstance(evidence, str) or not evidence.strip():
                return None
            h.safe(evidence)
        shape = prior.old.CHOICES
        if form.keys() != shape.keys() or any(
            form[k] not in options for k, options in shape.items()
        ):
            return None
        return {k: form[k] for k in shape}
    except ValueError:
        return None


def event(obj, now, tag, arm):
    typ = obj.get("type")
    if typ == "turn.completed":
        usage = obj.get("usage", {})
        return [
            "usage",
            now,
            [
                usage.get(k)
                for k in ("input_tokens", "cached_input_tokens", "output_tokens")
            ],
        ]
    if typ in ("turn.failed", "error"):
        return ["error", now]
    if typ not in ("item.started", "item.completed"):
        return None
    item = obj["item"]
    name = item["type"]
    if name == "agent_message" and typ == "item.completed":
        s = item["text"]
        if item.get("phase") == "commentary":
            return ["note", now, parse(s, tag, arm)]
        if item.get("phase") in (None, "final_answer"):
            return ["final", now, parse(s), h.digest(s)]
    if (
        name == "mcp_tool_call"
        and item.get("server") == "oncall"
        and item.get("tool") == "inspect"
    ):
        if typ == "item.started":
            return ["start", now]
        res = item.get("result") or {}
        blocks = res.get("content", [])
        args = item.get("arguments")
        page = args.get("page") if isinstance(args, dict) else None
        if (
            page in ("X", "Y")
            and args == {"page": page}
            and not item.get("error")
            and not res.get("isError")
            and len(blocks) == 1
            and blocks[0].get("type") == "text"
        ):
            return ["done", now, page, h.digest(blocks[0]["text"])]
        return ["failed_call", now]
    if name == "tool_call" and item.get("tool") == "exec":
        return None  # CLI's MCP transport. The actual calls are audited on both ends.
    if name not in ("reasoning", "agent_message", "todo_list"):
        return ["other", now]
    return None


def execute(root, idx, entry, plan):
    seat = (root / FOLDER / f"{idx:02}").resolve()
    stamp = seat / "public.json"
    if stamp.exists():
        need(h.get(stamp)["input"] == entry["input"])
        return
    prompt, config, tag = make(plan, entry["job"])
    need(h.digest([prompt, config, tag]) == entry["input"])
    work = seat / "empty"
    work.mkdir(parents=True)
    h.put(seat / "sample.json", config)
    seen = []
    began = time.time_ns()
    with subprocess.Popen(
        arguments(seat),
        cwd=work,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as p:

        def expire():
            if p.poll() is None:
                seen.append(["timeout", time.time_ns()])
                p.kill()

        timer = threading.Timer(LIMIT, expire)
        timer.daemon = True
        timer.start()
        try:
            p.stdin.write(prompt.encode())
            p.stdin.close()
            for line in p.stdout:
                now = time.time_ns()
                try:
                    item = event(json.loads(line), now, tag, entry["job"][-1])
                except (ValueError, KeyError, TypeError, AttributeError):
                    item = ["malformed", now]
                if item:
                    seen.append(item)
            p.wait()
        finally:
            timer.cancel()
            if p.poll() is None:
                p.kill()
    h.put(
        stamp,
        {
            "input": entry["input"],
            "began": began,
            "events": seen,
            "code": p.returncode,
            "end": time.time_ns(),
        },
    )
    print(idx, entry["job"], [v[0] for v in seen], flush=True)


def launch(root, pilot=True):
    lock = verified()
    need(
        subprocess.check_output([shutil.which("codex"), "--version"], text=True).strip()
        == lock["version"]
    )
    plan = prior.verified()
    if not pilot:
        from scripts import ping_sequence

        need(ping_sequence.readback(root, True)["advance"])
    for i, entry in enumerate(lock["jobs"], 1):
        if (i <= 6) == pilot:
            execute(root, i, entry, plan)
