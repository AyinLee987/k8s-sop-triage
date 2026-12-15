"""A small counterbalanced log reading check. Share one sanitized reader file per isolated session."""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.trajectory_cost import DEFAULT, audit, sources
from triage.holmes_io import parse_object, read_response
from triage.log_preview import split_output
from triage.log_table import pack

SAMPLE = {"FL02-r3": 34, "FL03-r2": 39, "FL03-r3": 27, "FL04-r2": 15, "FL09-r2": 14, "FL10-r3": 45}
STYLES = ("original", "columns", "protected")
METRICS = (
    "completed",
    "slow",
    "failed",
    "paired",
    "max_id",
    "max_ms",
    "checkout_slow",
    "checkout_max",
    "product_slow",
)
PROMPT = """以下是六页独立的脱敏前端日志。每页单独计算，行顺序不保证按时间排列。不要跨页关联。同一个请求的各行使用同一代号。
只统计 message 为 request complete 的完成行。请按下列顺序给出每页九项数据。
1. 完成行数
2. 耗时大于等于 180 毫秒的完成行数
3. 5xx 完成行数
4. 这些 5xx 中同页有同请求代号 request error 的个数
5. 全页最慢完成行的请求代号
6. 该行耗时（毫秒）
7. POST /cart/checkout 中达到 180 毫秒且状态为 2xx 的完成行数
8. POST /cart/checkout 所有状态的最大完成耗时（毫秒），无完成行填 null
9. GET /product/:id 中达到 180 毫秒的完成行数（所有状态）
用一个 JSON 对象返回，键为页码 A 至 F，值为上述九项组成的数组。只返回 JSON。
"""


def project(body, rng):
    """No dates, values from error text, original IDs, product identifiers or arbitrary paths."""
    aliases = list(range(100, 1000))
    rng.shuffle(aliases)
    known = {}
    rows = []
    for raw in body.splitlines():
        item = parse_object(raw)
        token = item.get("http.req.id")
        method = item.get("http.req.method")
        path = item.get("http.req.path")
        name = item.get("message")
        preserved = name in ("request complete", "request started", "request error")
        if token is not None and (not isinstance(token, str) or not token):
            raise ValueError("malformed request identity")
        if token not in known and token is not None:
            if not aliases:
                raise ValueError("page too large")
            known[token] = "Q" + str(aliases.pop())
        if preserved and token is None:
            raise ValueError("missing request identity")
        if path not in ("/", "/cart", "/cart/checkout", "/setCurrency"):
            path = (
                "/product/:id"
                if isinstance(path, str) and re.fullmatch("/product/[A-Z0-9]{10}", path)
                else "other"
            )
        row = {
            "http.req.id": known.get(token),
            "http.req.method": method if method in ("GET", "POST") else "other",
            "http.req.path": path,
            "message": name if preserved else "detail",
        }
        if name == "request complete":
            status = item.get("http.resp.status")
            took = item.get("http.resp.took_ms")
            if (
                type(status) is not int
                or not 100 <= status <= 599
                or type(took) is not int
                or not 0 <= took <= 10**7
            ):
                raise ValueError("invalid completion")
            row.update({"http.resp.status": status, "http.resp.took_ms": took})
        rows.append(row)
    return rows


def reference(rows):
    complete = [r for r in rows if r["message"] == "request complete"]
    ids = {r["http.req.id"] for r in complete}
    errors = {r["http.req.id"] for r in rows if r["message"] == "request error"}
    if not complete or len(ids) != len(complete):
        raise ValueError("ambiguous completion")
    ms = "http.resp.took_ms"
    maximum = max(r[ms] for r in complete)
    top = [r for r in complete if r[ms] == maximum]
    if len(top) != 1:
        raise ValueError("ambiguous maximum")
    checkout = [r for r in complete if (r["http.req.method"], r["http.req.path"]) == ("POST", "/cart/checkout")]
    product = [r for r in complete if (r["http.req.method"], r["http.req.path"]) == ("GET", "/product/:id")]
    failed = {r["http.req.id"] for r in complete if r["http.resp.status"] >= 500}
    return [
        len(complete),
        sum(r[ms] >= 180 for r in complete),
        len(failed),
        len(failed & errors),
        top[0]["http.req.id"],
        maximum,
        sum(200 <= r["http.resp.status"] < 300 and r[ms] >= 180 for r in checkout),
        max((r[ms] for r in checkout), default=None),
        sum(r[ms] >= 180 for r in product),
    ]


def layouts(rows):
    body = "\n".join(json.dumps(row, separators=(",", ":")) for row in rows)
    result = {"original": body}
    for name in STYLES[1:]:
        page = pack(body, protect=name == "protected")
        if page.restore() != body:
            raise ValueError("cannot reproduce the reading task")
        result[name] = page.text
    return result


def stage(src, out, seed):
    rng = random.Random(seed)
    selected = []
    for file in sources(src):
        if file.stem not in SAMPLE:
            continue
        raw = read_response(file)
        _, calls = audit(raw)
        idx = SAMPLE[file.stem]
        match = next(c for c in calls if c["call"] == idx)
        entry = raw["tool_calls"][idx - 1]["result"]
        if (
            not match["matched"]
            or match["tool"] != "fetch_pod_logs"
            or not entry["params"]["pod_name"].startswith("frontend-")
        ):
            raise ValueError("source page cannot be verified")
        rows = project(split_output(entry["data"])[0], rng)
        selected.append((file.stem, idx, reference(rows), layouts(rows)))
    if len(selected) != 6:
        raise ValueError("six fixed FL samples required")
    rng.shuffle(selected)
    readers = {}
    out.mkdir(parents=True, exist_ok=False)
    (out / "local").mkdir(mode=0o700)
    for reader in range(3):
        sheet = [PROMPT]
        plan = {}
        for position, (run, call, expected, options) in enumerate(selected):
            style = STYLES[(position + reader) % 3]
            key = chr(65 + position)
            plan[key] = {
                "run": run,
                "call": call,
                "style": style,
                "expected": expected,
                "altered": options[style] != options["original"],
            }
            sheet.extend([f"== {key} ==", options[style], ""])
        who = f"reader-{reader + 1}"
        (out / f"{who}.txt").write_text("\n".join(sheet), encoding="utf8", newline="\n")
        readers[who] = plan
    (out / "local" / "plan.json").write_text(
        json.dumps({"seed": seed, "readers": readers}, indent=2), encoding="utf8"
    )


def score(plan, answers):
    readers = plan["readers"]
    if set(readers) != set(answers) or len(readers) != 3:
        raise ValueError("need the three independent returns")
    totals = {mode: Counter(correct=0, perfect=0, fields=0, pages=0, altered=0) for mode in STYLES}
    misses = []
    for who, pages in readers.items():
        if set(answers[who]) != set(pages) or set(pages) != set("ABCDEF"):
            raise ValueError("missing or extra page")
        for page, meta in pages.items():
            values = answers[who][page]
            if type(values) is not list or len(values) != len(METRICS):
                raise ValueError("expected nine fields")
            row = totals[meta["style"]]
            wrong = [
                k
                for k, a, b in zip(METRICS, values, meta["expected"], strict=True)
                if type(a) is not type(b) or a != b
            ]
            row.update(
                fields=len(METRICS),
                correct=len(METRICS) - len(wrong),
                perfect=int(not wrong),
                pages=1,
                altered=int(meta["altered"]),
            )
            if wrong:
                misses.append({"page": page, "style": meta["style"], "fields": wrong})
    return {"totals": totals, "misses": misses}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("stage", "score"))
    p.add_argument("folder", type=Path)
    p.add_argument("--seed", type=int, default=20261215)
    args = p.parse_args()
    if args.action == "stage":
        stage(DEFAULT, args.folder, args.seed)
    else:
        plan = read_response(args.folder / "local" / "plan.json")
        answers = {f"reader-{n}": read_response(args.folder / f"reader-{n}.json") for n in range(1, 4)}
        print(json.dumps(score(plan, answers), indent=2))


if __name__ == "__main__":
    main()
