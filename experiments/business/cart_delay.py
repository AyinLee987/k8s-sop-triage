"""Compare checkout, cart and add latency on the same pinned loopback application.

A separate timing overlay observes the in-memory cache interface. No Redis instance,
network delay rule, production probe changes, deployment or model are involved.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import shutil
import time
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from triage.business_probe import run_once

from . import post_order, runtime, upstream

# Expected waits outside the cache on get/add/empty, then inside one read and one write (ms).
# For D03 the extra application delay on add deliberately mimics a read + write.
ARMS = {
    "D00": (0, 0, 0, 0, 0),
    "D01": (200, 200, 200, 0, 0),
    "D02": (0, 0, 0, 200, 200),
    "D03": (200, 400, 200, 0, 0),
    "D04": (100, 100, 100, 100, 100),
    "D05": (0, 0, 0, 200, 0),
    "D06": (0, 0, 0, 0, 200),
}
OPERATIONS = (("get", "R"), ("add", "RW"), ("get", "R"), ("get", "R"), ("empty", "W"), ("get", "R"))
CART = ("GET", "/cart", 200)
ENDPOINTS = (CART, ("POST", "/cart", 302), CART, ("POST", "/cart/checkout", 200), CART)
COLUMNS = ("initial", "add", "cart", "checkout", "after")


def install(root):
    """Caller must supply a fresh copy of the original sources, without the B-series interventions."""
    store = root / upstream.CART / "cartstore"
    file = store / "RedisCartStore.cs"
    if sha256(file.read_bytes()).hexdigest() != upstream.LOCK[file.relative_to(root).as_posix()]:
        raise ValueError("unexpected cart implementation")
    for method, op in (("AddItemAsync", "add"), ("GetCartAsync", "get"), ("EmptyCartAsync", "empty")):
        marker = f'Console.WriteLine($"{method} called'
        upstream._replace(
            file,
            marker,
            f'using var measurement = await CartDelay.Begin(userId, "{op}");\n            ' + marker,
        )
    source = file.read_text(encoding="utf8")
    for old, new in (
        ("await _cache.GetAsync(userId)", "await measurement.Read(_cache, userId)"),
        (
            "await _cache.SetAsync(userId, cart.ToByteArray())",
            "await measurement.Write(_cache, userId, cart.ToByteArray())",
        ),
    ):
        if source.count(old) != 2:
            raise ValueError("missing cache boundary")
        source = source.replace(old, new)
    file.write_text(source, encoding="utf8", newline="\n")
    for name in ("Probe.cs", "CartDelay.cs"):
        shutil.copyfile(upstream.HERE / "overlay" / name, store / name)


def _http(records):
    rows = [r for r in records if r.get("message") == "request complete"]
    if any(not isinstance(r.get(k), str) or not r[k].strip() for r in rows for k in ("http.req.id", "session")):
        raise ValueError("unexpected request identities")
    ids = {r.get("http.req.id") for r in rows}
    users = {r.get("session") for r in rows}
    if len(rows) != 5 or len(ids) != 5 or len(users) != 1:
        raise ValueError("unexpected request identities")
    session = users.pop()
    if not isinstance(session, str) or not re.fullmatch(
        r"b05e0001-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", session
    ):
        raise ValueError("unexpected session")
    values = {}
    for label, row, expected in zip(COLUMNS, rows, ENDPOINTS, strict=True):
        ms = row.get("http.resp.took_ms")
        code = row.get("http.resp.status")
        if (
            type(ms) is not int
            or not 0 <= ms <= 30_000
            or type(code) is not int
            or (row.get("http.req.method"), row.get("http.req.path"), code) != expected
        ):
            raise ValueError("unexpected HTTP completion")
        values[label] = ms
    return sha256(session.encode()).hexdigest().upper(), values


def _cart(rows, correlation):
    result = []
    for row, (op, sequence) in zip(rows, OPERATIONS, strict=True):
        if set(row) != {"op", "sequence", "readUs", "writeUs", "totalUs", "correlation"} or (
            row["op"],
            row["sequence"],
            row["correlation"],
        ) != (op, sequence, correlation):
            raise ValueError("cart invocation mismatch")
        total, read, write = row["totalUs"], row["readUs"], row["writeUs"]
        if (
            not all(type(v) is int and 0 <= v <= 30_000_000 for v in (total, read, write))
            or read + write > total
            or ("R" not in sequence and read)
            or ("W" not in sequence and write)
        ):
            raise ValueError("invalid cart measurement")
        result.append([total - read - write, read, write])
    return result


def _check(durations, http, case):
    if (
        not isinstance(http, dict)
        or set(http) != set(COLUMNS)
        or any(type(v) is not int or not 0 <= v <= 30_000 for v in http.values())
    ):
        raise ValueError("invalid HTTP timing")
    if case not in ARMS or not isinstance(durations, (list, tuple)) or len(durations) != len(OPERATIONS):
        raise ValueError("unexpected segment count or condition")
    get, add, clear, read, write = ARMS[case]
    for (op, s), segments in zip(OPERATIONS, durations, strict=True):
        if (
            not isinstance(segments, (list, tuple))
            or len(segments) != 3
            or any(type(v) is not int or not 0 <= v <= 30_000_000 for v in segments)
            or ("R" not in s and segments[1])
            or ("W" not in s and segments[2])
        ):
            raise ValueError("invalid cart timing")
        expected = (
            {"get": get, "add": add, "empty": clear}[op],
            read if "R" in s else 0,
            write if "W" in s else 0,
        )
        if any(
            v < max(delay - 20, 0) * 1000 or v > (delay + 80) * 1000
            for v, delay in zip(segments, expected, strict=True)
        ):
            raise RuntimeError(f"unexpected segment bounds for {case} {op}: {segments}")
    spans = [sum(v) / 1000 for v in durations]
    for elapsed, inside in zip(
        [http[k] for k in COLUMNS], [*spans[:3], sum(spans[3:5]), spans[5]], strict=True
    ):
        # Integer frontend milliseconds may round down. The observer includes other request work.
        if not -2 <= elapsed - inside <= 100:
            raise RuntimeError(f"HTTP and cart intervals incompatible for {case}: {elapsed}, {inside}")


def exercise(url, control, events, repeats):
    """Measure five HTTP requests, six cart invocations, seven cache operations per order."""
    front = events.parent / "front.log"
    local = Path(str(control) + ".measurements")
    if control.exists() or control.is_symlink() or local.exists() or local.is_symlink():
        raise ValueError("expected a fresh measurement sandbox")
    used, seen = set(), set()

    def order(case, *, expired=False, warm=False):
        files = (events, front, local)
        starts = [p.stat().st_size if p.exists() else 0 for p in files]
        if case != "D00":
            with control.open("x", encoding="ascii") as stream:
                stream.write(f"{case} {int(time.time()) - 61 * int(expired)}")
        try:
            probe = run_once(url, sandbox=True)
        finally:
            if case != "D00":
                control.unlink(missing_ok=True)
        if (
            probe.status != "ok"
            or probe.stage != "done"
            or probe.http_status != 200
            or probe.checkout_unconfirmed
        ):
            raise RuntimeError("invalid checkout")
        # Five complete requests must be visible before selecting their elapsed times.
        until = time.monotonic() + 2
        while True:
            records = post_order._rows(front, starts[1], pending=True)
            if sum(r.get("message") == "request complete" for r in records) >= 5:
                break
            if time.monotonic() > until:
                raise RuntimeError("incomplete frontend responses")
            time.sleep(0.01)
        post_order._verify_rpc("P00", post_order._rows(events, starts[0]), used)
        identity, http = _http(records)
        if identity in seen:
            raise ValueError("trial session reused")
        seen.add(identity)
        times = _cart(post_order._rows(local, starts[2]), identity)
        if not warm:
            _check(times, http, "D00" if expired else case)
        return {"http_ms": http, "segments_us": times}

    order("D00", warm=True)
    rows = []
    for _ in range(repeats):
        cases = list(ARMS)
        secrets.SystemRandom().shuffle(cases)
        for case in cases:
            sample = order(case)
            recovery = order("D00")
            rows.append({"case": case, "sample": sample, "recovery": recovery})
    for case in list(ARMS)[1:]:
        order(case, expired=True)
    if len(used) != len(seen) or len(seen) != len(rows) * 2 + len(ARMS):
        raise RuntimeError("sample count mismatch")
    return {"orders": len(seen), "repeats": repeats, "samples": rows}


def verify(source, repeats):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("expected 1 to 20 repetitions")
    with TemporaryDirectory(prefix="boutique-cart-delay-") as folder:
        root = Path(folder).resolve() / "lab"
        upstream.copy_sources(root, Path(source).resolve(strict=True))
        install(root)
        runtime.offline_build(root, post_order=True)
        control, events = root / "probe.control", root / "events.jsonl"
        with runtime.services(root, control, events) as url:
            return exercise(url, control, events, repeats)


NAMES = {
    "D00": "未加等待",
    "D01": "每个方法等 200 ms",
    "D02": "每次缓存读写等 200 ms",
    "D03": "读取和清空各等 200 ms，加购等 400 ms，均在方法内",
    "D04": "方法和每次读写分别等 100 ms",
    "D05": "只在读时等 200 ms",
    "D06": "只在写时等 200 ms",
}
VIEWS = (("cart", "checkout"), ("cart", "checkout", "add"), ("cart", "checkout", "add", "read", "write"))


def compatible(visible, tolerance):
    """Return all compatible profiles. Never choose the nearest one or use the case label."""
    plausible = []
    for key, (get, add, empty, read, write) in ARMS.items():
        predicted = {
            "cart": get + read,
            "add": add + read + write,
            "checkout": get + read + empty + write,
            "read": read,
            "write": write,
        }
        if all(abs(predicted[name] - value) <= tolerance for name, value in visible.items()):
            plausible.append(key)
    return plausible


def _difference(row):
    sample, control = row["sample"], row["recovery"]
    values = {k: sample["http_ms"][k] - control["http_ms"][k] for k in ("cart", "add", "checkout")}
    for idx, name in enumerate(("outside", "read", "write")):
        values[name] = (sample["segments_us"][1][idx] - control["segments_us"][1][idx]) / 1000
    return values


def summarize(data):
    """Compare the *same* paired observations after progressively revealing more measurements."""
    rows = data["samples"]
    repeats = data["repeats"]
    if (
        type(repeats) is not int
        or not 1 <= repeats <= 20
        or type(data["orders"]) is not int
        or data["orders"] != 2 * len(rows) + len(ARMS)
        or len(rows) != len(ARMS) * repeats
    ):
        raise ValueError("inconsistent order count")
    profiles = {k: [] for k in ARMS}
    tests = {str(e): [{"unique": 0, "ambiguous": 0, "incompatible": 0} for _ in VIEWS] for e in (30, 50, 80)}
    for row in rows:
        key = row["case"]
        if key not in profiles:
            raise ValueError("unexpected profile")
        for which, target in (("sample", key), ("recovery", "D00")):
            hist = row[which]
            http, segments = hist["http_ms"], hist["segments_us"]
            _check(segments, http, target)
        values = _difference(row)
        profiles[key].append(values)
        for tolerance, bins in tests.items():
            for view, hits in zip(VIEWS, bins, strict=True):
                possible = compatible({k: values[k] for k in view}, int(tolerance))
                field = (
                    "incompatible" if key not in possible else "unique" if len(possible) == 1 else "ambiguous"
                )
                hits[field] += 1
    if any(len(v) != repeats for v in profiles.values()):
        raise ValueError("unbalanced profile counts")
    medians = {
        k: {f: round(median(x[f] for x in group), 1) or 0 for f in group[0]} for k, group in profiles.items()
    }
    return {"medians": medians, "sensitivity": tests, "pairs": len(rows), "orders": data["orders"]}


def report(data):
    summary = summarize(data)
    rows = [
        "# 一次加购能帮助区分哪些延迟",
        "",
        f"本轮 {data['orders']} 笔本地订单，含预热、恢复与过期开关。{summary['pairs']} 对计时，每种条件 {data['repeats']} 对。",
        "每笔分别减去紧随其后同一组进程、全新会话的正常耗时。下表取差值中位数，单位毫秒。各列单独取中位数，不能逐项相加。",
        "",
        "| 等待设置 | 查看购物车 | 加购 | 下单 | 加购方法内其余部分 | 加购读 | 加购写 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for k, m in summary["medians"].items():
        rows.append(
            "| "
            + " | ".join(
                [NAMES[k], *(str(m[f]) for f in ("cart", "add", "checkout", "outside", "read", "write"))]
            )
            + " |"
        )
    rows.extend(
        [
            "",
            "## 逐笔对照",
            "",
            "从七种已知实验条件出发，只保留每个可见指标均在容差内的候选。每格依次为唯一匹配、仍有多解、真实条件落在范围外的配对数。容差用于观察计时抖动对结论的影响。",
            "",
            "| 容差 | 查看购物车和下单 | 再看加购 | 再看加购内部读写 |",
            "|---|---:|---:|---:|",
        ]
    )
    for tol, bins in summary["sensitivity"].items():
        rows.append(
            "| ±"
            + tol
            + " ms | "
            + " | ".join(f"{b['unique']} / {b['ambiguous']} / {b['incompatible']}" for b in bins)
            + " |"
        )
    rows.extend(
        [
            "",
            "按每次缓存调用等待和按业务方法分别等待，都能产生查看购物车、加购、下单约 200、400、400 毫秒的增量。加购耗时有助于检验每次 RPC 是否都多出同一段时间。仅靠三个 HTTP 用时还无法确定等待发生在哪里。",
            "这里使用内存缓存，读写各自的计时包含实验加入的等待，不能推算真实 Redis 命令数、网络往返或历史故障位置。统计结果仅适用于设定的七种条件。",
            "",
        ]
    )
    return "\n".join(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists() or args.out.is_symlink():
        parser.error("expected a fresh output file")
    data = verify(args.source, args.repeats)
    with args.out.open("x", encoding="utf8") as f:
        json.dump(data, f, indent=2)
    print(report(data))
