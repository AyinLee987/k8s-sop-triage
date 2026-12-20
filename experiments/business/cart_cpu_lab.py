"""Measure an isolated /cart route on Linux cgroup v2, with no cluster or network listeners."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import selectors
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from . import upstream

_COUNT = 12
_WINDOW = 5.22
_QUOTAS = ((25, 20), (25, 200), (200, 20), (200, 200))
_SHAPES = ("spaced", "burst")
_KEYS = ("usage_usec", "nr_periods", "nr_throttled", "throttled_usec")

# Match the CPU work of a single log_shipper.py batch, with a fixed duration.
# No log forwarding and no dependency between this process and the application.
_SHIPPER = """import hashlib,os,sys,time
buf=os.urandom(1<<18)
print("READY", os.getpid())
for line in sys.stdin:
    if line=="stop\\n":break
    if line!="flush\\n":raise ValueError("unknown command")
    start=time.process_time()
    while time.process_time()-start<0.024:
        hashlib.sha256(buf).digest()
    print("done")
"""


def _require(value):
    if not value:
        raise ValueError("incomplete or inconsistent local CPU measurement")


def _read(proc, timeout=12):
    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        if not sel.select(timeout):
            raise TimeoutError("local worker did not answer")
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("local worker exited early")
    return line.rstrip()


def _send(proc, command):
    proc.stdin.write(command + b"\n")
    proc.stdin.flush()


def _group(pid, quota):
    cgroup = Path(f"/proc/{pid}/cgroup").read_text().strip()
    _require(cgroup.startswith("0::/"))
    root = Path("/sys/fs/cgroup")
    group = (root / cgroup[4:]).resolve(strict=True)
    _require(group.is_relative_to(root) and group.name.endswith(".scope"))
    _require((group / "cpu.max").read_text().split() == [str(quota * 100), "100000"])
    for parent in group.parents:
        if parent == root:
            break
        _require((parent / "cpu.max").read_text().split()[0] == "max")
    _require((group / "cgroup.procs").read_text().split() == [str(pid)])
    return group


def _stat(group):
    pairs = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
    return {k: int(pairs[k]) for k in _KEYS}


def _delta(start, end):
    result = {k: end[k] - start[k] for k in _KEYS}
    _require(all(v >= 0 for v in result.values()) and result["usage_usec"] > 0)
    return result


@contextmanager
def _worker(work, mode, quota=None):
    env = {
        k: os.environ[k]
        for k in ("PATH", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "HOME")
        if k in os.environ
    }
    env["GOMAXPROCS"] = "1"
    cmd = []
    if quota is not None:
        _require(quota in (20, 25, 200))
        cmd += [
            "systemd-run",
            "--user",
            "--quiet",
            "--collect",
            "--scope",
            "-p",
            f"CPUQuota={quota / 10:g}%",
            "-p",
            "CPUQuotaPeriodSec=100ms",
            "--",
        ]
    if mode == "shipper":
        cmd += [sys.executable, "-I", "-S", "-u", "-c", _SHIPPER]
    else:
        _require(mode in ("Frontend", "Peer"))
        cmd += ["./cart-test", f"-test.run=^TestCartCPU{mode}$", "-test.timeout=75s"]
    with subprocess.Popen(
        cmd, cwd=work, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0
    ) as proc:
        try:
            signal = _read(proc)
            if not signal.startswith(b"READY "):
                raise RuntimeError(f"unexpected local worker status: {signal[:130]!r}")
            pid = int(signal.split()[1])
            group = _group(pid, quota) if quota else None
            yield proc, group
            if quota:
                _require(_group(pid, quota) == group)
            _send(proc, b"stop")
            output, _ = proc.communicate(timeout=10)
            _require(proc.returncode == 0 and (mode == "shipper" or output.strip() == b"PASS"))
        finally:
            if proc.poll() is None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def _request(work, when):
    # A fresh Unix connection for each client. No DNS, proxy or external network.
    delay = when - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(4)
        sent = time.monotonic()
        sock.connect(str(work / "cart.sock"))
        sock.sendall(
            b"GET /cart HTTP/1.1\r\nHost: localhost\r\nCookie: shop_session-id=viewer\r\nConnection: close\r\n\r\n"
        )
        with http.client.HTTPResponse(sock) as response:
            response.begin()
            content = response.read()
            elapsed = time.monotonic() - sent
            _require(
                response.status == 200
                and b"Your shopping cart is empty!" in content
                and b"</html>" in content
            )
    return {"late_us": round((sent - when) * 1e6), "duration_us": round(elapsed * 1e6)}


def _sample(pool, work, shape, front, shipper, *, target=None):
    proc, side = shipper
    if target is not None:
        time.sleep(max(0, target - 0.1 - time.monotonic()))
    before = _stat(front), _stat(side)
    if target is None:
        target = time.monotonic() + 0.1
    tasks = [
        pool.submit(_request, work, target + (i * _WINDOW / _COUNT if shape == "spaced" else 0))
        for i in range(_COUNT)
    ]
    time.sleep(max(0, target - time.monotonic()))
    _send(proc, b"flush")
    requests = [f.result() for f in tasks]
    _require(_read(proc, timeout=3) == b"done")
    time.sleep(max(0, target + _WINDOW - time.monotonic()))
    return {
        "requests": requests,
        "frontend": _delta(before[0], _stat(front)),
        "shipper": _delta(before[1], _stat(side)),
    }


@contextmanager
def _workers(work, quotas):
    with (
        _worker(work, "Peer"),
        _worker(work, "Frontend", quotas[0]) as (_, front),
        _worker(work, "shipper", quotas[1]) as shipper,
        ThreadPoolExecutor(max_workers=_COUNT) as pool,
    ):
        _require(front != shipper[1])
        _request(work, time.monotonic())
        time.sleep(0.35)
        yield pool, front, shipper


def _pair(work, quotas, shapes):
    _require(len(shapes) == 2 and set(shapes) == set(_SHAPES))
    with _workers(work, quotas) as (pool, front, shipper):
        return {shape: _sample(pool, work, shape, front, shipper) for shape in shapes}


def plan():
    for block, order in enumerate(((0, 1, 3, 2), (2, 3, 1, 0), (1, 2, 0, 3)), 1):
        for j, pos in enumerate(order):
            yield block, _QUOTAS[pos], _SHAPES if (block + j) % 2 else _SHAPES[::-1]


@contextmanager
def _workspace(bundle):
    _require(sys.platform == "linux" and os.getuid() != 0)
    with tempfile.TemporaryDirectory(prefix="cart-cpu-") as td:
        work = Path(td)
        target = work / "cart-test"
        shutil.copyfile(bundle / "cart-test", target)
        target.chmod(0o700)
        for name in upstream.LOCK:
            if name.startswith("src/frontend/templates/"):
                template = Path(name).relative_to(upstream.FRONTEND)
                data = (bundle / template).read_bytes()
                _require(upstream.sha256(data).hexdigest() == upstream.LOCK[name])
                (work / template).parent.mkdir(exist_ok=True)
                (work / template).write_bytes(data)
        yield work


def measure(bundle, *, smoke=False):
    with _workspace(bundle) as work:
        for block, pair, shapes in plan():
            samples = _pair(work, pair, shapes)
            yield {"block": block, "frontend_m": pair[0], "shipper_m": pair[1], "samples": samples}
            if smoke:
                break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True, help="trusted local output of cart_cpu_build")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    with args.out.open("x", encoding="utf8") as file:
        for row in measure(args.bundle, smoke=args.smoke):
            print(json.dumps(row, separators=(",", ":")), file=file, flush=True)
            print(
                row["block"],
                row["frontend_m"],
                row["shipper_m"],
                [
                    round(statistics.median(r["duration_us"] for r in s["requests"]) / 1000, 2)
                    for s in row["samples"].values()
                ],
                [s["frontend"]["nr_throttled"] for s in row["samples"].values()],
                [s["shipper"]["nr_throttled"] for s in row["samples"].values()],
                flush=True,
            )
