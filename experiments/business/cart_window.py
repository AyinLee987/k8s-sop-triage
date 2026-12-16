"""Can a failed GET outside the completion window delay an in-window POST? Loopback only."""

from __future__ import annotations

import argparse
import http.client
import json
import secrets
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from triage import remediate
from triage.business_probe import DEFAULT_PRODUCT, MAX_BYTES, _target
from triage.holmes_io import _same_json, read_response
from triage.log_time import timestamp_ns

from . import cart_race, post_order, runtime, upstream

CUTOFF_MS = 120
PHASES = ("fail_enter", "add_wait", "fail_release", "add_acquired", "set_enter", "set_done")
ARMS = ("shared", "isolated")
MS = 1_000_000
METRICS = ("requests", "http_500", "slow_180ms", "slow_non_error", "p50_ms")


def install(root):
    folder = root / upstream.CART
    for path in (folder / "Startup.cs", folder / "cartstore/RedisCartStore.cs"):
        if sha256(path.read_bytes()).hexdigest() != upstream.LOCK[path.relative_to(root).as_posix()]:
            raise ValueError("expected an unmodified cart service")
    anchor = "services.AddDistributedMemoryCache();\n                "
    upstream._replace(
        folder / "Startup.cs",
        anchor + "services.AddSingleton<ICartStore, RedisCartStore>();",
        anchor
        + "services.AddSingleton<ICartStore>(provider => new WindowStore("
        + "provider.GetRequiredService<Microsoft.Extensions.Caching.Distributed.IDistributedCache>()));",
    )
    shutil.copyfile(upstream.HERE / "overlay/CartWindow.cs", folder / "cartstore/CartWindow.cs")


def _get_failure(port, session):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.request("GET", "/cart", headers={"Cookie": f"shop_session-id={session}; shop_currency=USD"})
        response = conn.getresponse()
        body = response.read(MAX_BYTES + 1)
        if response.status != 500 or len(body) > MAX_BYTES or response.length:
            raise ValueError("unexpected failing GET response")
    finally:
        conn.close()


def _monitor(rows):
    """Pass just this slice to the same parser and statistics code used by the observer."""
    payload = "\n".join(json.dumps(r, allow_nan=False) for r in rows)
    output = SimpleNamespace(ok=True, stdout=payload)
    local = SimpleNamespace(_run=lambda *_: output)
    result = remediate.observe(local, "", min_seconds=0, max_seconds=0)
    if result.get("observation_error") or result["invalid_requests"] or result["duplicate_requests"]:
        raise ValueError("invalid request sample")
    return {k: result[k] for k in METRICS}


def _clock(span_ns, elapsed_ms):
    # The monotonic timer starts before logging. Elapsed milliseconds are truncated.
    if abs(span_ns - elapsed_ms * MS) > 5 * MS:
        raise ValueError("inconsistent frontend clocks")


def _front(rows, sessions, *, on_window=None):
    """Verify exactly two interleaved HTTP requests. Do not expose identifiers or exception text."""
    expected = (
        ["request started", "view user cart", "request error", "request complete"],
        ["request started", "adding to cart", "request complete"],
    )
    groups = [[], []]
    order = []
    if (
        type(rows) is not list
        or not isinstance(sessions, (list, tuple))
        or len(sessions) != 2
        or any(type(s) is not str or not s.strip() for s in sessions)
        or sessions[0] == sessions[1]
    ):
        raise ValueError("expected two distinct synthetic sessions")
    for row in rows:
        if type(row) is not dict or type(row.get("message")) is not str:
            raise ValueError("invalid event")
        key = sessions.index(row.get("session"))
        if row.get("http.req.path") != "/cart" or row.get("http.req.method") != ("GET", "POST")[key]:
            raise ValueError("unexpected route")
        if row["message"] in ("request started", "request complete"):
            order.append((key, row["message"]))
        groups[key].append(row)
    if order[:2] != [(0, "request started"), (1, "request started")]:
        raise ValueError("unexpected request starts")
    ids = set()
    times = []
    for i, group in enumerate(groups):
        if [r["message"] for r in group] != expected[i]:
            raise ValueError("incomplete HTTP evidence")
        key = group[0].get("http.req.id")
        if (
            type(key) is not str
            or not key.strip()
            or key in ids
            or any(r.get("http.req.id") != key for r in group)
        ):
            raise ValueError("ambiguous HTTP correlation")
        ids.add(key)
        stamps = [timestamp_ns(r.get("timestamp")) for r in group]
        if None in stamps or sorted(stamps) != stamps:
            raise ValueError("invalid request clock")
        last = group[-1]
        code, duration = last.get("http.resp.status"), last.get("http.resp.took_ms")
        if type(code) is not int or code != (500, 302)[i] or type(duration) is not int or duration < 0:
            raise ValueError("unexpected completion")
        _clock(stamps[-1] - stamps[0], duration)
        times.append((stamps[0], stamps[-1], duration))
    add = groups[1][1]
    if add.get("product") != DEFAULT_PRODUCT or type(add.get("quantity")) is not int or add["quantity"] != 2:
        raise ValueError("incorrect POST argument")
    fixed = times[1][0] + CUTOFF_MS * MS
    if not times[0][0] <= times[1][0] <= timestamp_ns(groups[0][2]["timestamp"]) <= times[0][1]:
        raise ValueError("not overlapping")
    window = [r for r in rows if timestamp_ns(r["timestamp"]) >= fixed]
    if on_window is not None:
        on_window(fixed, tuple(window))
    offsets = [end - times[1][0] for _, end, _ in times]
    return {
        "get_ms": times[0][2],
        "post_ms": times[1][2],
        "get_lead_ns": times[1][0] - times[0][0],
        "get_error_ns": timestamp_ns(groups[0][2]["timestamp"]) - times[1][0],
        "get_end_ns": offsets[0],
        "post_end_ns": offsets[1],
        "all": _monitor(rows),
        "window": _monitor(window),
    }


def _rpc(rows):
    if type(rows) is not list or len(rows) != 6 or any(type(r) is not dict for r in rows):
        raise ValueError("unexpected number of RPCs")
    fail, add = (r.get("session") for r in rows[:2])
    if fail == add or any(type(v) is not int or v <= 0 for v in (fail, add)):
        raise ValueError("unbound RPCs")

    def read(key, lines, status="OK"):
        return {"session": key, "method": "cartservice.GetCart", "lines": lines, "status": status}

    expected = [read(fail, 0), read(add, 0)]
    error = read(fail, 0, "FailedPrecondition")
    success = {"session": add, "method": "cartservice.AddItem", "status": "OK"}
    if rows[2].get("method") == "cartservice.GetCart":
        expected.extend((error, success))
    else:
        expected.extend((success, error))
    expected.extend((read(fail, 0), read(add, 1)))
    if not _same_json(rows, expected):
        raise ValueError("invalid RPC pair")
    return fail, add


def _paired(port, control, users, arm):
    ready, times = (Path(str(control) + suffix) for suffix in (".ready", ".times"))
    if arm not in ARMS or any(p.exists() or p.is_symlink() for p in (control, ready, times)):
        raise ValueError("control already used or invalid arm")
    with control.open("xb") as out:
        out.write(arm.encode("ascii"))
    with ThreadPoolExecutor(max_workers=1) as workers:
        pending = workers.submit(_get_failure, port, users[0])
        deadline = time.monotonic() + 5
        while not ready.is_file():
            if pending.done() or time.monotonic() > deadline:
                raise RuntimeError("failure gate did not open")
            time.sleep(0.002)
        cart_race._post(port, users[1], quantity=2)
        pending.result(timeout=8)
    result = read_response(times)
    for p in (control, ready, times):
        p.unlink()
    return result


def _sample(port, control, events, arm, used, *, on_window=None):
    users = tuple(prefix + str(uuid.uuid4())[8:] for prefix in ("b05e0031", "b05e0032"))
    front = events.parent / "front.log"
    start = events.stat().st_size if events.exists() else 0
    if any(cart_race._cart(port, u) != 0 for u in users):
        raise ValueError("expected new carts")
    http_start = front.stat().st_size
    timing = _paired(port, control, users, arm)
    deadline = time.monotonic() + 2
    while True:
        raw = post_order._rows(front, http_start, pending=True)
        if sum(r.get("message") == "request complete" for r in raw) >= 2:
            break
        if time.monotonic() > deadline:
            raise RuntimeError("missing completion")
        time.sleep(0.01)
    http = _front(raw, users, on_window=on_window)
    if [cart_race._cart(port, u) for u in users] != [0, 2]:
        raise ValueError("incorrect final cart contents")
    sessions = _rpc(post_order._rows(events, start))
    if used.intersection(sessions):
        raise ValueError("reused a session between arms")
    used.update(sessions)
    return {"arm": arm, "http": http, "cache_us": timing}


def capture(source, repeats, *, on_window=None):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("expected one through twenty pairs")
    with TemporaryDirectory(prefix="boutique-window-") as folder:
        root = Path(folder).resolve() / "lab"
        upstream.copy_sources(root, Path(source).resolve(strict=True))
        install(root)
        runtime.offline_build(root)
        control, events = root / "control", root / "events.jsonl"
        with runtime.services(root, control, events) as url:
            host, port = _target(url, True)
            if host != "127.0.0.1":
                raise ValueError("loopback only")
            used = set()
            pairs = []
            # Alternate order to limit warmup bias. Keep the first pair separately.
            start = secrets.randbelow(2)
            for i in range(repeats + 1):
                order = ARMS if (i + start) % 2 else ARMS[::-1]
                pairs.append([_sample(port, control, events, arm, used, on_window=on_window) for arm in order])
    return {
        "version": 1,
        "revision": upstream.REVISION,
        "cutoff_ms": CUTOFF_MS,
        "warmup": pairs[0],
        "pairs": pairs[1:],
    }


def _metrics(get_ms, post_ms):
    durations = sorted(n for n in (get_ms, post_ms) if n is not None)
    return {
        "requests": len(durations),
        "http_500": int(get_ms is not None),
        "slow_180ms": sum(ms >= 180 for ms in durations),
        "slow_non_error": int(post_ms is not None and post_ms >= 180),
        "p50_ms": durations[len(durations) // 2] if durations else None,
    }


def _shape(row, keys):
    if type(row) is not dict or set(row) != set(keys):
        raise ValueError("invalid projection")


def _validate(row):
    _shape(row, ("arm", "http", "cache_us"))
    http, t = row["http"], row["cache_us"]
    _shape(
        http, ("get_ms", "post_ms", "get_lead_ns", "get_error_ns", "get_end_ns", "post_end_ns", "all", "window")
    )
    _shape(t, PHASES)
    if row["arm"] not in ARMS or any(type(v) is not int or not 0 <= v <= 4_000_000 for v in t.values()):
        raise ValueError("unexpected cache timing")
    if not (
        t["fail_enter"] <= t["add_wait"] <= t["fail_release"]
        and t["add_wait"] <= t["add_acquired"] <= t["set_enter"] <= t["set_done"]
        and (
            t["fail_release"] <= t["add_acquired"]
            if row["arm"] == "shared"
            else t["add_acquired"] <= t["fail_release"]
        )
    ):
        raise ValueError("inconsistent cache timing")
    for k in ("get_ms", "post_ms", "get_lead_ns", "get_error_ns", "get_end_ns", "post_end_ns"):
        if type(http[k]) is not int or not 0 <= http[k] <= (10_000 if k.endswith("_ms") else 10_000 * MS):
            raise ValueError("invalid HTTP timing")
    if http["get_error_ns"] > http["get_end_ns"]:
        raise ValueError("late error")
    _clock(http["get_end_ns"] + http["get_lead_ns"], http["get_ms"])
    _clock(http["post_end_ns"], http["post_ms"])
    # Compare elapsed intervals only. Never align wall clocks between processes.
    # HTTP times are truncated to milliseconds while the cache uses microseconds.
    if (
        t["set_done"] - t["add_wait"] > (http["post_ms"] + 1) * 1000
        or t["fail_release"] - t["fail_enter"] > (http["get_ms"] + 1) * 1000
        or (t["fail_release"] - t["add_wait"]) * 1000 > http["get_error_ns"] + 5 * MS
    ):
        raise ValueError("cache interval does not fit its HTTP request")
    cutoff = CUTOFF_MS * MS
    full = _metrics(http["get_ms"], http["post_ms"])
    partial = _metrics(
        http["get_ms"] if http["get_end_ns"] >= cutoff else None,
        http["post_ms"] if http["post_end_ns"] >= cutoff else None,
    )
    if not _same_json(http["all"], full) or not _same_json(http["window"], partial):
        raise ValueError("incorrect monitor summary")


def _pair(pair):
    if type(pair) is not list or len(pair) != 2:
        raise ValueError("missing paired observations")
    for r in pair:
        _validate(r)
    by_arm = {r["arm"]: r for r in pair}
    if set(by_arm) != set(ARMS):
        raise ValueError("missing comparison arm")
    windows = [r["http"]["window"] for r in pair]
    matched = all(w["requests"] == 1 and w["http_500"] == 0 for w in windows)
    shared, isolated = (by_arm[k]["http"] for k in ARMS)
    waited = [r["cache_us"]["add_acquired"] - r["cache_us"]["add_wait"] for r in (by_arm[k] for k in ARMS)]
    return {
        "only_add_in_both": matched,
        "post_delta_ms": shared["post_ms"] - isolated["post_ms"],
        "slot_wait_delta_us": waited[0] - waited[1],
        "crossed_180ms": (shared["post_ms"] >= 180 > isolated["post_ms"]) if matched else None,
    }


def analyze(capture):
    """Keep every scheduled pair even if a completion crosses the preset cutoff."""
    from statistics import median

    _shape(capture, ("version", "revision", "cutoff_ms", "warmup", "pairs"))
    if (
        type(capture["version"]) is not int
        or capture["version"] != 1
        or capture["revision"] != upstream.REVISION
        or type(capture["cutoff_ms"]) is not int
        or capture["cutoff_ms"] != CUTOFF_MS
        or type(capture["pairs"]) is not list
        or not 1 <= len(capture["pairs"]) <= 20
    ):
        raise ValueError("unsupported experiment version")
    warmup = capture["warmup"]
    _pair(warmup)
    pairs = capture["pairs"]
    checks = [_pair(pair) for pair in pairs]
    if any(a[0]["arm"] == b[0]["arm"] for a, b in zip([warmup, *pairs[:-1]], pairs, strict=True)):
        raise ValueError("comparison order did not alternate")
    rows = [r for pair in pairs for r in pair]
    by_arm = {}
    for key in ARMS:
        trials = [r for r in rows if r["arm"] == key]
        by_arm[key] = {
            "post_ms": median(r["http"]["post_ms"] for r in trials),
            "slot_wait_us": median(r["cache_us"]["add_acquired"] - r["cache_us"]["add_wait"] for r in trials),
            "set_us": median(r["cache_us"]["set_done"] - r["cache_us"]["set_enter"] for r in trials),
            "included_5xx": sum(r["http"]["window"]["http_500"] for r in trials),
            "included_adds": sum(r["http"]["post_end_ns"] >= CUTOFF_MS * MS for r in trials),
        }
    first = max(r["http"]["get_end_ns"] for r in rows) // MS + 1
    last = min(r["http"]["post_end_ns"] for r in rows) // MS
    return {
        "scheduled": len(pairs),
        "only_add_in_both": sum(r["only_add_in_both"] for r in checks),
        "crossed_180ms": sum(r["crossed_180ms"] is True for r in checks),
        "median_post_delta_ms": median(r["post_delta_ms"] for r in checks),
        "median_slot_wait_delta_us": median(r["slot_wait_delta_us"] for r in checks),
        "arms": by_arm,
        "common_cutoff_range_ms": [first, last] if first <= last else None,
        "pairs": checks,
    }


def report(data):
    return {
        "note": "首次预热另存。按加购开始后 120 毫秒筛选前端时间戳，再用原监控统计。真实服务只在本机运行，缓存读取名额和等待为实验设定。未请求 Kubernetes。",
        "analysis": analyze(data),
        "capture": data,
    }


def replay(path):
    archived = read_response(path)
    result = report(archived.get("capture"))
    if not _same_json(archived, result):
        raise ValueError("capture and replay disagree")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", type=Path)
    inputs.add_argument("--replay", type=Path)
    parser.add_argument("--pairs", type=int)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.is_symlink() or args.out.exists():
        parser.error("use a new filename")
    if args.replay and args.pairs is not None:
        parser.error("--pairs requires a new experiment")
    try:
        if args.replay:
            result = replay(args.replay)
        else:
            result = report(capture(args.source, 8 if args.pairs is None else args.pairs))
        with args.out.open("x", encoding="utf8", newline="\n") as out:
            out.write(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - logs, identifiers, and toolchain details stay in the lab
        parser.exit(2, "Cannot verify local cache timing, request correspondence or output.\n")
    print(json.dumps({k: v for k, v in result["analysis"].items() if k != "pairs"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
