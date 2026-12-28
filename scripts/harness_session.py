"""One private, ephemeral Codex session. No access to benchmark labels or cluster tools."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

EXECUTOR = "gpt-6.2-sol"
EDITOR = "gpt-6.3-astra"
READER = Path(__file__).resolve().parents[1] / "triage" / "harness_reader.py"


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def put(path, obj):
    with path.open("x", encoding="utf-8") as fp:
        fp.write(encode(obj))


def get(path):
    return json.loads(path.read_text(encoding="utf-8"))


def schema(**fields):
    props = {}
    for key, value in fields.items():
        if isinstance(value, str):
            props[key] = {"type": value}
        elif isinstance(value, list):
            props[key] = {"type": "string", "enum": value}
        else:
            props[key] = value
    return {
        "type": "object",
        "properties": props,
        "additionalProperties": False,
        "required": list(props),
    }


def safe(text):
    if re.search(
        r"BEGIN [A-Z ]*PRIVATE KEY|Bearer [a-zA-Z0-9._-]{12,}|sk-[a-zA-Z0-9_-]{24,}|"
        r"\bF[TLV]\d\d-r\d\b|grades_final|kubeconfig\s*[:=]\s*\S",
        text,
        re.IGNORECASE,
    ):
        raise ValueError("blocked private or labelled input")


def arguments(folder, model, reader):
    args = [
        shutil.which("codex"),
        "exec",
        "-m",
        model,
        "-c",
        'model_reasoning_effort="high"',
        "--no-subagents",
        "--skip-git-repo-check",
        "--ephemeral",
        "--json",
        "-s",
        "read-only",
        "--ignore-user-config",
        "--disable",
        "shell_tool",
        "--disable",
        "plugins",
        "-c",
        'web_search="disabled"',
        "--output-schema",
        str(folder / "schema.json"),
    ]
    if reader:
        args += [
            "-c",
            "mcp_servers.archive.command="
            + json.dumps(Path(sys.executable).as_posix()),
            "-c",
            "mcp_servers.archive.args="
            + json.dumps(["-I", "-B", "-S", READER.as_posix(), folder.as_posix()]),
        ]
    return args + ["-"]


def decode(raw, folder, reader, *, library=False, receipt_count=None):
    """Audit tool identities and the reader's independent ledger, including failed calls."""
    if receipt_count is not None and (
        not reader or library or type(receipt_count) is not int or receipt_count < 1
    ):
        raise ValueError("invalid fixed receipt count")
    final, issues, usage, queries, bad = "", [], [], [], []
    for line in raw.splitlines():
        ev = json.loads(line)
        kind = ev.get("type")
        if kind == "item.completed":
            item = ev["item"]
            name = item["type"]
            if name == "agent_message" and item.get("phase") in (None, "final_answer"):
                final = item["text"]
            elif (
                name == "mcp_tool_call"
                and reader
                and (item["server"], item["tool"]) == ("archive", "receipt")
            ):
                queries.append(item["arguments"]["issued"])
                if item.get("error") or (item.get("result") or {}).get("isError"):
                    bad.append("receipt")
            elif name == "tool_call" and item.get("tool") == "exec" and reader:
                # CLI transport for MCP discovery/invocation. Actual nested calls
                # emit separate typed events, audited against the receipt ledger.
                continue
            elif name not in ("agent_message", "reasoning", "todo_list"):
                bad.append(name)
        elif kind == "turn.completed":
            usage.append(ev["usage"])
        elif kind in ("turn.failed", "error"):
            issues.append(str(ev.get("error", ev.get("message", "")))[:420])
    logs = [
        get(f) for f in sorted(folder.glob("[0-9]*.json"), key=lambda p: int(p.stem))
    ]
    if not (len(usage) == 1 and final and not issues and not bad):
        raise ValueError("incomplete, unexpected tool or failed session " + str(bad))
    if reader:
        ids = [e["issued"] for e in logs]
        size_ok = 0 <= len(ids) <= 1 if library else 1 <= len(ids) <= 2
        if receipt_count is not None:
            size_ok = len(ids) == receipt_count
        if not (
            size_ok and all(x["ok"] for x in logs) and sorted(ids) == sorted(queries)
        ):
            raise ValueError("receipt audit failed")
    elif logs or queries:
        raise ValueError("editor has tool calls")
    return {"result": json.loads(final), "usage": usage[0], "reads": logs}


def call(folder, prompt, shape, replies=None, *, fixed_read=False, library=False):
    folder = folder.resolve()
    reader = replies is not None
    if library and (not reader or len(replies) != 1):
        raise ValueError("expected one private library slot")
    if reader and fixed_read:
        raise ValueError("cannot open tools in a fixed-evidence session")
    model = EXECUTOR if (reader and not library) or fixed_read else EDITOR
    safe(prompt)
    if reader:
        safe(encode(replies))
        if not READER.is_file():
            raise FileNotFoundError(READER)
    ident = digest([model, prompt, shape, replies])
    if (folder / "session.json").is_file():
        old = get(folder / "session.json")
        if old["input_hash"] != ident:
            raise ValueError("refuse changed inputs")
        return old
    if (folder / "completed.json").is_file():
        # A clean CLI exit was persisted but the decoder did not finish.
        # Never launch a replacement turn just because this folder exists.
        request = get(folder / "input.json")
        if (
            request != {"prompt": prompt, "model": model, "input_hash": ident}
            or shape != get(folder / "schema.json")
            or (folder / "library.json").is_file() != library
            or reader
            and get(folder / "replies.json") != replies
        ):
            raise ValueError("cannot recover from different inputs")
        data = decode(
            (folder / "events.jsonl").read_bytes(), folder, reader, library=library
        )
        data.update(
            model=model,
            effort="high",
            input_hash=ident,
            seconds=get(folder / "completed.json")["elapsed"],
        )
        put(folder / "session.json", data)
        return data
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "workspace").mkdir()
    put(folder / "schema.json", shape)
    put(folder / "input.json", {"prompt": prompt, "model": model, "input_hash": ident})
    if library:
        put(folder / "library.json", {"read_limit": 1})
    if reader:
        put(folder / "replies.json", replies)
    start = time.monotonic()
    args = arguments(folder, model, reader)
    with (
        (folder / "events.jsonl").open("xb") as out,
        (folder / "err.log").open("xb") as err,
    ):
        run = subprocess.run(
            args,
            input=prompt.encode(),
            cwd=folder / "workspace",
            stdout=out,
            stderr=err,
            timeout=300,
            check=False,
        )
    if run.returncode:
        raise RuntimeError(f"Codex exited {run.returncode}, inspect private logs")
    put(folder / "completed.json", {"elapsed": round(time.monotonic() - start, 2)})
    data = decode(
        (folder / "events.jsonl").read_bytes(), folder, reader, library=library
    )
    data.update(
        model=model,
        effort="high",
        input_hash=ident,
        seconds=round(time.monotonic() - start, 2),
    )
    put(folder / "session.json", data)
    return data
