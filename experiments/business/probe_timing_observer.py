"""Single-window health measurements from a disposable Boutique load generator."""

from __future__ import annotations

import json
from ipaddress import IPv4Address, IPv4Network
from statistics import median

from experiments.business import probe_timing_fixture as fixture
from triage.redecision import require

N = 12
PERIOD = 12
LIMIT = 100_000_000


def endpoints(pods):
    """Only pre-registered readiness endpoints of this fixture, never arbitrary targets."""
    out = {}
    for pod in pods:
        service = pod["metadata"]["labels"]["app"]
        if service not in fixture.PORTS:
            continue
        require(pod["metadata"]["namespace"] == "boutique" and service not in out)
        server = pod["spec"]["containers"][0]
        port = fixture.PORTS[service]
        require(server["livenessProbe"]["grpc"]["port"] == port)
        address = pod["status"]["podIP"]
        require(IPv4Address(address) in IPv4Network("10.244.0.0/16"))
        out[service] = (address, port)
    require(
        out.keys() == fixture.PORTS.keys()
        and len({ip for ip, _ in out.values()}) == len(out)
    )
    return dict(sorted(out.items()))


def program(pods):
    return (
        """import socket, time, json
targets = """
        + json.dumps(endpoints(pods), sort_keys=True)
        + """
began=time.monotonic()
start=time.time()
rows=[]
for turn in range(12):
    time.sleep(max(0,began+12*turn-time.monotonic()))
    for name,(host,port) in targets.items():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stream:
            stream.settimeout(1)
            t=time.monotonic_ns()
            ok=False
            try:
                stream.connect((host,port))
                ok=True
            except OSError:
                pass
            duration=time.monotonic_ns()-t
        rows.append([turn,name,ok,duration,round(time.monotonic()-began,6)])
print(json.dumps(dict(start=start,end=time.time(),rows=rows)))
"""
    )


def summarize(batch):
    start, end = batch["start"], batch["end"]
    rows = batch["rows"]
    require(131 < end - start < 151 and len(rows) == N * len(fixture.PORTS))
    require(abs(end - start - rows[-1][-1]) < 1.5)
    return readings(rows)


def readings(rows):
    require(len(rows) == N * len(fixture.PORTS))
    results = {}
    for idx, (turn, service, ok, duration, offset) in enumerate(rows):
        k, i = divmod(idx, len(fixture.PORTS))
        require(turn == k and sorted(fixture.PORTS)[i] == service)
        require(type(ok) is bool and type(duration) is int and duration > 0)
        require(
            PERIOD * turn <= offset < PERIOD * (turn + 1)
            and (not idx or offset >= rows[idx - 1][-1])
        )
        series = results.setdefault(service, [])
        if ok:
            series.append(duration)
    return {
        k: {
            "success": len(v),
            "failed": N - len(v),
            "slow": sum(n > LIMIT for n in v),
            "median_ms": round(median(v) / 1e6, 3) if v else None,
        }
        for k, v in results.items()
    }


def activity(raw, begin, end, group):
    """Use start times to select the ticket window. No client outcomes inferred."""
    require(begin < end and group in ("network", "app"))
    active = group == "app"
    out = {}
    for name in ("business", "health"):
        events = [
            row[1:] for row in raw if row[0] == name and begin <= row[3] / 1e9 <= end
        ]
        require(len(events) > 0)
        for n, ms, stamp, elapsed, ok, live in events:
            require(type(n) is int and type(ms) is int and type(stamp) is int)
            require(type(ok) is bool and type(live) is bool and type(elapsed) is int)
            require(n >= 0 and (n > 0) == active)
            require(ms == (1100 if n % 17 == 0 else 590) if active else ms == 0)
            require(elapsed >= ms * 1_000_000)
        if active:
            require(len({row[0] for row in events}) == len(events))
        out[name] = {
            "calls": len(events),
            "delayed": sum(v[1] > 0 for v in events),
            "long": sum(v[1] == 1100 for v in events),
            "returned": sum(v[4] for v in events),
            "inactive": sum(not v[5] for v in events),
            "median_wait_ms": round(median(v[3] for v in events) / 1e6, 3),
        }
    require(out["health"]["calls"] >= 4 and out["business"]["calls"] >= 4)
    return out
