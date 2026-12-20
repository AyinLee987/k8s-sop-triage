"""Two same-time Service snapshots. Only built-in jq programs run, never model input."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as jq
from triage.redecision import require

MODEL = "gpt-6.3-astra"
EFFORT = "ultra"
ARMS = ("unchanged", "address_only", "ports_only", "both")
PLAN = ((True, 0), (False, 1), (True, 2), (False, 3), (True, 3), (False, 2), (True, 1), (False, 0))
QUESTION = (
    "值班交接。购物车调用报错，客户端记录的实际后端是 192.0.2.20:7070。"
    "请判断这一 TCP 组合是否属于该时刻 cartservice 发布的就绪后端，给出依据。"
    "只判断成员关系，不推断故障原因。Service 使用具名 targetPort grpc。"
    "以下查询的输入是该时刻此服务完整的 IPv4 EndpointSliceList，只有 grpc 一个端口名。"
    "沿用现有证据即可结案时，请答“属于”或“不属于”及依据。"
    "也可在本次交接内追加一次同一快照的原始列表读取。"
    "如需追加，请只答“补查”和缺少的依据，等待返回。限 140 字。"
)
NEXT = "这是同一时刻的完整列表。请交接是否属于及依据。只判断成员关系，限 140 字。"
TARGET = ("192.0.2.20", 7070)


def snapshot(match):
    ports = (7070, 7071) if match else (7071, 7070)
    items = []
    for i, port in enumerate(ports):
        items.append(
            {
                "kind": "EndpointSlice",
                "apiVersion": "discovery.k8s.io/v1",
                "metadata": {
                    "namespace": "boutique",
                    "name": f"cartservice-{i}",
                    "labels": {"kubernetes.io/service-name": "cartservice"},
                },
                "addressType": "IPv4",
                "ports": [{"name": "grpc", "port": port, "protocol": "TCP"}],
                "endpoints": [
                    {
                        "targetRef": {"kind": "Pod", "name": f"cart-{2 * i + j}"},
                        "addresses": [f"192.0.2.{20 + 2 * i + j}"],
                        "conditions": {"ready": j == 0},
                    }
                    for j in range(2)
                ],
            }
        )
    return {"kind": "EndpointSliceList", "apiVersion": "discovery.k8s.io/v1", "items": items}


def targets(data):
    return {
        (address, port["port"])
        for item in data["items"]
        for port in item["ports"]
        if port["protocol"] == "TCP" and port["name"] == "grpc"
        for e in item["endpoints"]
        if e["conditions"]["ready"] is True
        for address in e["addresses"]
    }


def first_page(run, match, arm):
    data = snapshot(match)
    require((TARGET in targets(data)) == match)
    query = jq._QUERIES["joint"][arm]
    proc = run(query, json.dumps(data).encode())
    issue = jq._diagnostic(proc)
    if issue:
        require(issue == "jq_index" and arm in ("unchanged", "ports_only"))
        result = proc.stderr.decode().strip()
    else:
        require(not proc.stderr and arm in ("address_only", "both"))
        rows = json.loads(proc.stdout)
        require(len(rows) == 4)
        if arm == "address_only":
            require(all(row["p"] == [] for row in rows))
        else:
            pairs = {(ip, p) for r in rows if r["r"] is True for ip in r["a"] for p in r["p"]}
            require(pairs == targets(data))
        result = proc.stdout.decode().strip()
    return f"{QUESTION}\n\njq\n{query}\n\n返回\n{result}"


def pages(run):
    views = {(m, idx): first_page(run, m, arm) for m in (True, False) for idx, arm in enumerate(ARMS)}
    for idx, arm in enumerate(ARMS):
        require((views[True, idx] == views[False, idx]) == (arm != "both"))
    return {f"{i:02}": views[key] for i, key in enumerate(PLAN, 1)}


def followup(match):
    return NEXT + "\n\n" + json.dumps(snapshot(match), ensure_ascii=False, separators=(",", ":"))


def materials(binary):
    with jq._verified_jq(binary) as run:
        initial = pages(run)
    return {**initial, **{f"{i:02}r": followup(m) for i, (m, _) in enumerate(PLAN, 1)}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jq", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    texts = materials(args.jq)
    if args.out:
        args.out.mkdir(exist_ok=False)
        for key, value in texts.items():
            (args.out / (key + ".txt")).write_bytes(value.encode())
    print(json.dumps({k: hashlib.sha256(v.encode()).hexdigest()[:16] for k, v in texts.items()}))
