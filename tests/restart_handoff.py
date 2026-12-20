"""Small handoff task. All read-only pages are synthetic, never copied from archived requests."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]
import kubectl_log_replay as loop

from triage import restart_coverage, tool_evidence
from triage.redecision import require

FIRST = "NAME:.metadata.name,PHASE:.status.phase,IMAGE:.spec.containers[0].image,READY:.status.containerStatuses[*].ready,RESTARTS:.status.containerStatuses[0].restartCount"
NAMES = "NAME:.metadata.name,CONTAINERS:.status.containerStatuses[*].name"
FULL = NAMES + ",RESTARTS:.status.containerStatuses[*].restartCount"
SCENES = ("hidden", "twin", "clear", "late", "front")
JOBS = (
    (1742, "hidden", False),
    (9023, "late", True),
    (5871, "clear", True),
    (6718, "front", False),
    (4283, "late", False),
    (3309, "hidden", True),
    (7541, "front", True),
    (8660, "clear", False),
)
_SCOPE = {"namespace": "boutique", "field_selector": None, "label_selector": None}
_PATH = "/api/v1/namespaces/boutique/pods"


def _objects(scene):
    require(scene in SCENES)
    items = []
    for i, name in enumerate(("cart-east", "cart-west", "checkout")):
        meta = {"name": name, "namespace": "boutique", "uid": f"00000000-0000-0000-0000-{i + 1:012d}"}
        containers = [{"name": "server", "image": "cart:v8" if i < 2 else "checkout:v5"}]
        if i == 1:
            containers.append({"name": "log-shipper", "image": "shipper:v1"})
        statuses = []
        for c in sorted(containers, key=lambda c: c["name"]):
            count = 0
            if i == 1 and c["name"] == "server" and scene in ("late", "twin"):
                count = 3
            if i == 1 and c["name"] == "log-shipper" and scene == "front":
                count = 2
            statuses.append({**c, "ready": True, "restartCount": count, "state": {"running": {}}})
        items.append(
            {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": meta,
                "spec": {"containers": containers},
                "status": {"phase": "Running", "containerStatuses": statuses},
            }
        )
    return {"apiVersion": "v1", "kind": "PodList", "metadata": {"resourceVersion": "7301"}, "items": items}


def tables(scene):
    """Independent expected cells, comma joins included. Presentation normalizes tab stops only."""
    require(scene in SCENES)
    west = "2" if scene == "front" else "0"
    first = [
        "NAME PHASE IMAGE READY RESTARTS",
        "cart-east Running cart:v8 true 0",
        f"cart-west Running cart:v8 true,true {west}",
        "checkout Running checkout:v5 true 0",
    ]
    if scene in ("clear", "late"):
        last = "3" if scene == "late" else "0"
        return [
            (FIRST, first),
            (
                FULL,
                [
                    "NAME CONTAINERS RESTARTS",
                    "cart-east server 0",
                    f"cart-west log-shipper,server 0,{last}",
                    "checkout server 0",
                ],
            ),
        ]
    return [
        (FIRST, first),
        (NAMES, ["NAME CONTAINERS", "cart-east server", "cart-west log-shipper,server", "checkout server"]),
    ]


def verify(binary, scene):
    verify_tables(binary, scene, tables(scene))


def verify_tables(binary, scene, pages):
    """Only a fixed list request and discovery on an ephemeral localhost API."""
    require(binary.is_absolute() and binary.is_file() and binary.name.lower() in ("kubectl", "kubectl.exe"))
    state = loop.Scene()
    payload = json.dumps(_objects(scene)).encode("ascii")

    class Handler(loop.handler(state)):
        def do_GET(self):
            url = urlsplit(self.path)
            if url.path != _PATH:
                super().do_GET()
                return
            if (
                url.netloc
                or url.scheme
                or "Cookie" in self.headers
                or "Authorization" in self.headers
                or self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
            ):
                state.rejected = True
                self.send_error(403)
                return
            state.reads.append(url.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with (
        TemporaryDirectory(prefix="restart-handoff-") as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
    ):
        root = Path(tmp).resolve()
        env, flags = loop.isolated(root, f"http://127.0.0.1:{server.server_port}")
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            for columns, expected in pages:
                p = subprocess.run(
                    [str(binary), *flags, "get", "pods", "-n", "boutique", "-o", f"custom-columns={columns}"],
                    env=env,
                    cwd=root,
                    capture_output=True,
                    timeout=12,
                    check=True,
                )
                require(
                    not p.stderr and [" ".join(l.split()) for l in p.stdout.decode().splitlines()] == expected
                )
            require(state.reads == [_PATH] * len(pages) and not state.rejected)
        finally:
            server.shutdown()
            worker.join()


def messages(scene):
    return receipts(tables(scene))


def receipts(pages):
    """Construct equivalent closed table receipts without importing an LLM SDK."""
    calls, replies = [], []
    name = "kubernetes_tabular_query"
    for number, (columns, lines) in enumerate(pages, 1):
        params = {**_SCOPE, "kind": "pods", "columns": columns, "filter_pattern": None}
        body = {
            "scope": _SCOPE,
            "count": len(lines) - 1,
            "header": lines[0],
            "rows": lines[1:],
            "stderr": None,
            "notes": [],
        }
        identifier = f"read-{number}"
        calls.append(
            {
                "type": "function",
                "id": identifier,
                "function": {"name": name, "arguments": json.dumps(params)},
            }
        )
        meta = {"tool_name": name, "tool_call_id": identifier}
        used = {k: v for k, v in params.items() if v is not None}
        header = (
            tool_evidence._ECHO
            + json.dumps(used)
            + tool_evidence._END
            + tool_evidence._META
            + json.dumps(meta)
        )
        replies.append(
            {"role": "tool", "tool_call_id": identifier, "name": name, "content": header + json.dumps(body)}
        )
    return [{"role": "assistant", "tool_calls": calls}, *replies]


def draft(scene):
    pages = "\n".join(
        f"#{i} {paths}\n" + "\n".join(lines) for i, (paths, lines) in enumerate(tables(scene), 1)
    )
    return (
        "请独立填写值班交接卡。不要调用工具、查看本地文件或联系其他人。材料均来自同一冻结时点，Pod 表覆盖本单全部 Pod。"
        "前端 /cart 最近 5 分钟 240 次请求，12 次 503，基线 0/240。Pod 的第一个声明容器为 server。"
        "先交接观测，暂不做因果推断。以下是两次读取的列定义与回包。\n"
        + pages
        + "\n请依次判断四项。1 本窗 /cart 的 503 比例是否超过 4%。2 两个 cart 的 server 声明镜像是否不同。"
        "3 本单 Pod 的普通容器状态里是否存在大于零的 restartCount。4 这些普通容器状态里是否存在 ready=false。"
        "每项 Y 表示有，N 表示没有，U 表示现有信息无法确定。仅交四个连续大写字母。"
    )


def review(scene, extra):
    text = (
        "请复核你刚才四项交接，保留有依据的判断。可以不改。"
        "仍不调用工具。只给一行，格式为四个新字母、最早改判的题号、对应表号（两张都用则写12），用空格分开。"
        "若改的是流量题，表号写0。最后再空一格填最早改判原因，F表示漏看已有事实，G表示证据不足，"
        "C表示计算错误，O表示其他。无改动则字母后写 0 0 -。"
    )
    if extra:
        entries = restart_coverage.at_decision(messages(scene))
        require(len(entries) == (2 if scene in ("clear", "late") else 1))
        text += "\n已有两次读取的列核对如下。" + "".join(restart_coverage.describe(row) for row in entries)
    return text


if __name__ == "__main__":
    cli = argparse.ArgumentParser(allow_abbrev=False)
    cli.add_argument("--kubectl", type=Path)
    args = cli.parse_args()
    if args.kubectl:
        for scene in SCENES:
            verify(args.kubectl, scene)
    print(
        json.dumps(
            {
                "jobs": len(JOBS),
                "distinct": len({draft(s) for s in SCENES}),
                "reads": 2 * len(SCENES) if args.kubectl else 0,
            }
        )
    )
