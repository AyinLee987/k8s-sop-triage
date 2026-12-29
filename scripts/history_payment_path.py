"""R207. Check the two observed edges of a gap. They are not a traced RPC."""

import hashlib
import re
from collections import Counter

from scripts import history_cross as x
from triage import (
    clock_evidence as clk,
)
from triage import (
    holmes_io as io,
)
from triage import (
    tool_evidence,
)
from triage import (
    trajectory as tr,
)

h, require, ROOT = x.h, x.require, x.ROOT
LOCK = "22dbc8733a1674edd7a234da8ba61e2951201a35cea720b926718fe23f8b0c8c"
IMAGE = "us-central1-docker.pkg.dev/google-samples/microservices-demo/checkoutservice"
TAG = IMAGE + ":v0.10.3"
MS = 10**6
TARGETS = (199, 205, 215, 180)
# Hand-located public anchors, not a classifier. Include both supporting and limiting claims.
NOTES = {
    "FL10-r1": {
        11: "报价返回",
        44: "其余五条腿",
        64: "单向加延迟",
        80: "从外部时间戳看两者完全一样",
    },
    "FL10-r2": {40: "运费", 41: "上一次下游响应", 56: "离开发起方后"},
    "FL10-r3": {
        10: "这一跳",
        38: "运费 1",
        64: "全部落在",
        66: "运费换算",
        67: "日志**完全空白",
    },
    "FV02-r1": {
        23: "GetQuote",
        37: "1 次 currency Convert",
        58: "convertCurrency(运费)",
    },
    "FV02-r2": {25: "currency ×N", 67: "空转"},
    "FV02-r3": {
        23: "Convert",
        35: "无任何 RPC",
        56: "从被调用到收到",
        77: "secondary",
        79: "中间没有任何 RPC",
        104: "无法区分",
    },
}


def sources():
    files = {
        s: x.task.archive_check.ROOT
        / next(k for k, v in x.old.BATCHES.items() if s.startswith(v))
        / (s + ".json")
        for s in NOTES
    }
    require(
        h.digest(
            {s: hashlib.sha256(f.read_bytes()).hexdigest() for s, f in files.items()}
        )
        == LOCK
    )
    return files


def coverage(edges):
    """Maximum number of claims with distinct quote rows AND distinct payment rows."""

    def best(i, starts, ends):
        if i == len(edges):
            return 0
        score = 0
        for a, b in edges[i]:
            if a in starts or b in ends:
                continue
            score = max(score, 1 + best(i + 1, starts | {a}, ends | {b}))
            if score == len(edges) - i:
                return score
        return max(score, best(i + 1, starts, ends))

    return best(0, set(), set())


def pairs(q, z, values, tol):
    return [
        [
            (i, j)
            for i, (u, _) in enumerate(q)
            for j, (v, _) in enumerate(z)
            if v > u and abs(v - u - a * MS) <= tol * MS
        ]
        for a in values
    ]


def gaps(q, z, fx, issued):
    out = {}
    for tol in (0, 1, 10):
        edges = pairs(q, z, TARGETS, tol)
        out[str(tol)] = {
            "candidates": list(map(len, edges)),
            "distinct": coverage(edges),
        }
        if tol != 1:
            continue
        matches = []
        for target, choices in zip(TARGETS, edges, strict=True):
            for i, j in choices:
                u, a = q[i]
                v, b = z[j]
                matches.append(
                    {
                        "ms": target,
                        "ns": v - u,
                        "endpoints": [
                            [issued[r["call"]], r["line"], r["visible_from"]]
                            for r in (a, b)
                        ],
                        "fx_inside": sum(u < t < v for t, _ in fx),
                        "nearest_fx_ms": min(abs(t - u) for t, _ in fx) // MS
                        if fx
                        else None,
                    }
                )
        out["1"]["matches"] = matches
    return out


def images_and_logs(raw, events, issued, turns):
    req, reply = io.completed_tools(io.evidence_history(raw))
    tags, digests = [], []
    counts = Counter()
    for rec, e in zip(raw["tool_calls"], events, strict=True):
        if e["status"] != "success":
            continue
        cid = rec["tool_call_id"]
        u = tr._arguments(req[cid])
        m = reply[cid]
        if u is None:
            require(e["tool"] == "kubernetes_jq_query" and IMAGE not in m["content"])
            continue
        log = e["tool"] == "fetch_pod_logs" and e.get("service") in (
            "checkoutservice",
            "currencyservice",
        )
        version = e["tool"] in (
            "kubernetes_jq_query",
            "kubernetes_tabular_query",
        ) and u.get("kind") in ("pods", "deployments")
        if not (version or log):
            continue
        b = tr._log_body(m["content"])
        if version and IMAGE not in b:
            continue
        require(not tool_evidence.problem(rec, u, m, b, compare_archive=True))
        require(e["turn"] + 1 == e["visible_from"] <= turns)
        if version:
            require(u["namespace"] == "boutique")
            pos = [e["visible_from"], issued[e["call"]], u["kind"]]
            if re.search(re.escape(TAG) + r'(?=\s|"|$)', b):
                tags.append(pos)
            if IMAGE + "@sha256:" in b:
                require(u["kind"] == "pods" and "containerStatuses" in u["jq_expr"])
                rows = [
                    item
                    for item in io.parse_object(b)["results"]
                    if item["name"].startswith("checkoutservice-")
                ]
                require(
                    any(
                        st["name"] == "server"
                        and st["ready"] is True
                        and st["image"] == TAG
                        and re.fullmatch(
                            re.escape(IMAGE) + r"@sha256:[0-9a-f]{64}", st["imageID"]
                        )
                        for row in rows
                        for st in row["statuses"]
                    )
                )
                digests.append(pos)
        elif e["service"] == "checkoutservice":
            counts["caller_pages"] += 1
            counts["charge_terms"] += len(
                re.findall(r"charge|charging", b, re.IGNORECASE)
            )
        else:
            for line in b.splitlines():
                if '"conversion request successful"' not in line:
                    continue
                row = io.parse_object(line.split("/server: ")[-1])
                require(
                    row
                    and set(row)
                    == {"hostname", "message", "name", "pid", "severity", "time"}
                    and row["message"] == "conversion request successful"
                )
                counts["fx_repeat_included"] += 1
    return dict(tag=min(tags), runtime=sorted(digests), **counts)


def audit(slot, data):
    body = x.task.extract(data)
    lines = body["body"].splitlines()
    require(all(key in lines[n - 1] for n, key in NOTES[slot].items()))
    history = io.evidence_history(data)
    turns = [m for m in history if m["role"] == "assistant"]
    require(
        not io.tool_history_problem(data) and io.replay_counts_match(data, len(turns))
    )
    params = {}
    events = clk.reviewed_events(data, tr.review(data), params)
    require(events is not None)
    issued = clk._issued(data)
    out = images_and_logs(data, events, issued, len(turns))
    _, single, mixed = clk._index(data, events, params, canonical=True)
    rows = single + mixed

    def kind(k):
        return [(t, r) for t, r in rows if r["kind"] == k]

    q, z, fx = map(kind, ("quote_end", "charge", "converted"))
    out.update(
        slot=slot,
        turns=len(turns),
        progress=[
            i for i, m in enumerate(turns[:-1], 1) if (m.get("content") or "").strip()
        ],
        lines=list(NOTES[slot]),
        payment=[
            i for i, v in enumerate(body["list"], 1) if "paymentservice" in v["object"]
        ],
        counts=[len(q), len(z), len(fx), len(kind("paid"))],
    )
    if slot == "FV02-r3":
        require(", ".join(map(str, TARGETS)) + "ms" in lines[34])
        out["gaps"] = gaps(q, z, fx, issued)
    return out


def report():
    return [audit(s, io.read_response(f)) for s, f in sources().items()]


if __name__ == "__main__":
    print(h.encode(report()))
