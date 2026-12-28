"""Container metrics for the pods of one namespace, the way a monitoring system would show them.

  python scripts/pod_metrics.py [--namespace boutique] [--window 15]

Reads the kubelet's cAdvisor endpoint twice, `--window` seconds apart, and prints one table: CPU usage against the
limit, how often the container was throttled (in the window and since it started), memory, and the pod interface's
packet / drop / error counters. This is what the agent could not see before: it had no way to tell "the container is
being CPU-throttled" from "the delay is somewhere else".

Credentials: the pod list comes from the diagnosing account ($KUBECONFIG, read-only on the namespace); the metrics come
from the kubelet with a token that may only read node metrics ($METRICS_TOKEN_FILE, k8s/rbac-metrics.yaml). The kubelet's
serving certificate on kind is self-signed, so it is not verified (same as metrics-server on kind); the connection stays
inside Docker's private network. The token is never printed.
"""

from __future__ import annotations

import argparse
import calendar
import json
import math
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

WANTED = (
    "container_cpu_usage_seconds_total",
    "container_cpu_cfs_periods_total",
    "container_cpu_cfs_throttled_periods_total",
    "container_cpu_cfs_throttled_seconds_total",
    "container_memory_working_set_bytes",
    "container_network_receive_packets_total",
    "container_network_transmit_packets_total",
    "container_network_receive_packets_dropped_total",
    "container_network_transmit_packets_dropped_total",
    "container_network_receive_errors_total",
    "container_network_transmit_errors_total",
)
LINE = re.compile(r"^(\w+)\{(.*)\}\s+(\S+)(?:\s+(\d+))?$")
LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


MEMORY = "container_memory_working_set_bytes"
USAGE = "container_cpu_usage_seconds_total"
PERIODS = "container_cpu_cfs_periods_total"
THROTTLED = "container_cpu_cfs_throttled_periods_total"


class Metrics(dict):
    """Keep the historical aggregate mapping but retain each series in memory for safe differencing."""

    def __init__(self):
        super().__init__()
        self.members = {}
        self.invalid = set()

    def add(self, name, labels, value, timestamp):
        if name in self.invalid:
            return
        identity = tuple(labels.get(key, "") for key in ("container", "id", "cpu", "interface"))
        bucket = self.members.setdefault(name, {})
        previous, last = self.get(name, (0.0, 0))
        # A restarted container may briefly have old and new cgroups in a single sample.
        # CPU may have one 'total' series or per-core series, but not both.
        conflict = any(
            name.startswith("container_network_")
            or (
                other[0] == identity[0]
                and (
                    other[1] != identity[1]
                    or name != USAGE
                    or other[2] in ("", "total")
                    or identity[2] in ("", "total")
                )
            )
            for other in bucket
        )
        if (
            conflict
            or identity in bucket
            or value < 0
            or not math.isfinite(previous + value)
            or (name in (PERIODS, THROTTLED) and not value.is_integer())
        ):
            self.invalid.add(name)
            self.pop(name, None)
            self.members.pop(name, None)
            return
        bucket[identity] = value, timestamp
        self[name] = previous + value, max(last, timestamp)


def _series(row, name):
    if name not in row:
        return {}
    return getattr(row, "members", {}).get(name, {None: row[name]})


def _changes(a, b, name):
    left, right = _series(a, name), _series(b, name)
    if not left or left.keys() != right.keys():
        return {}
    changes = {}
    for key, (end, t1) in right.items():
        start, t0 = left[key]
        seconds = (t1 - t0) / 1000 if t0 and t1 else 0
        if (
            end < start
            or min(end, start) < 0
            or bool(t0) != bool(t1)
            or seconds <= 0
            or not all(map(math.isfinite, (end, start, seconds)))
        ):
            return {}
        changes[key] = (end - start, seconds)
    return changes


def _cfs(row):
    total, hit = _series(row, PERIODS), _series(row, THROTTLED)
    return bool(
        total
        and total.keys() == hit.keys()
        and all(hit[k][1] == total[k][1] and 0 <= hit[k][0] <= total[k][0] for k in total)
    )


def parse(text: str, namespace: str, by_container: bool = False, *, exact_cfs: bool = False) -> dict:
    """{pod: {metric: (value, timestamp_ms)}} summed over the pod's containers (network series are per pod, eth0 only).
    by_container: keys are "pod/container" and the network series are left out.
    exact_cfs: reject CFS numbers changed by conversion to float in the offline paired reader.
    The default agent table stays per Pod."""
    out: dict = {}
    for line in text.splitlines():
        if not line.startswith("container_"):
            continue
        m = LINE.match(line)
        if not m or m.group(1) not in WANTED:
            continue
        labels = dict(LABEL.findall(m.group(2)))
        if labels.get("namespace") != namespace or not labels.get("pod"):
            continue
        name = m.group(1)
        if name.startswith("container_network_"):
            if by_container or labels.get("interface") != "eth0":
                continue
        elif labels.get("container") in ("", "POD", None):  # the pod-level cgroup and the pause container
            continue
        try:
            value = float(m.group(3))
            if (exact_cfs and name in (PERIODS, THROTTLED)
                    and (not math.isfinite(value) or Decimal(m.group(3)) != value)):
                raise ValueError("inexact CFS count")
            ts = int(m.group(4)) if m.group(4) else 0
            if ts > 2**63 - 1:
                raise ValueError("bad timestamp")
        except (ValueError, InvalidOperation):
            value, ts = math.nan, 0
        key = f"{labels['pod']}/{labels['container']}" if by_container else labels["pod"]
        out.setdefault(key, Metrics()).add(name, labels, value, ts)
    return out


def cpu_m(text: str | None) -> float | None:
    if not text:
        return None
    return float(text[:-1]) if text.endswith("m") else float(text) * 1000


def mem_mi(text: str | None) -> float | None:
    if not text:
        return None
    units = {"Ki": 1 / 1024, "Mi": 1, "Gi": 1024, "K": 1 / 1048.576, "M": 1 / 1.048576, "G": 953.674}
    for u, k in units.items():
        if text.endswith(u):
            return float(text[: -len(u)]) * k
    return float(text) / 1048576


def _cpu_members(row, metric, pod):
    """CPU must cover all declared containers. CFS can omit containers without CPU limits."""
    declared = pod.get("containers")
    limited = pod.get("limited")
    keys = _series(row, metric)
    if "containers" not in pod:  # Older reports do not include the Pod container inventory.
        required = limited if metric == PERIODS else None
        return not required or set(required) <= {k[0] for k in keys if k is not None}
    if (
        not isinstance(declared, list)
        or not declared
        or not all(isinstance(name, str) and name for name in declared)
        or len(set(declared)) != len(declared)
        or not keys
        or None in keys
    ):
        return False
    groups = {key[0]: key[1] for key in keys}
    if (
        not groups.keys() <= set(declared)
        or any(not group.strip() for group in groups.values())
        or len(set(groups.values())) != len(groups)
    ):
        return False
    if metric == USAGE and groups.keys() != set(declared):
        return False
    if (
        metric == PERIODS
        and limited is not None
        and (
            not isinstance(limited, list)
            or not all(isinstance(name, str) and name in groups for name in limited)
            or len(set(limited)) != len(limited)
        )
    ):
        return False
    companion = PERIODS if metric == USAGE else USAGE
    return not any(
        key and key[0] in groups and key[1] and groups[key[0]] != key[1] for key in _series(row, companion)
    )


def _working_set(a, b, expected):
    """The second sample is a gauge. Validate identity and freshness, never subtract the first gauge."""
    first, second = _series(a, MEMORY), _series(b, MEMORY)
    if not second or first.keys() != second.keys() or None in second:
        return None
    groups = {key[0]: key[1] for key in second}
    if (
        len(groups) != len(second)
        or len(set(groups.values())) != len(groups)
        or any(not group.strip() for group in groups.values())
    ):
        return None
    if expected is not None and (
        not isinstance(expected, list)
        or not all(isinstance(name, str) and name for name in expected)
        or len(expected) != len(groups)
        or set(expected) != groups.keys()
    ):
        return None
    # If a CPU series identifies the same named container differently, the two
    # measurements cannot safely be presented as the same container instance.
    for row in (a, b):
        for key in _series(row, USAGE):
            if key and key[0] in groups and key[1] and groups[key[0]] != key[1]:
                return None
    for key, (current, now) in second.items():
        previous, then = first[key]
        if not (0 < then < now and previous % 1 == current % 1 == 0):
            return None
    return b[MEMORY][0]


def _cfs_interval(a, b, totals):
    """Only call after both counters and member deltas have passed the table checks."""
    active = [key for key, (delta, _) in totals.items() if delta > 0]
    if not active or None in totals:
        return None
    groups = {key[1] for key in totals}
    if len(groups) != len(totals) or not all(group.strip() for group in groups):
        return None
    # The maximum timestamp of the Pod aggregate may belong to a different series.
    left, right = _series(a, PERIODS), _series(b, PERIODS)
    pairs = {(left[k][1], right[k][1]) for k in active}
    if len(pairs) != 1:
        return "各计数序列的采样端点不一致"
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    try:
        times = [epoch + timedelta(milliseconds=stamp) for stamp in pairs.pop()]
    except OverflowError:
        return None
    return " 至 ".join(t.isoformat(timespec="milliseconds").replace("+00:00", "Z") for t in times)


def table(pods: list[dict], first: dict, second: dict, window: float, *, legacy_window=False) -> str:
    """One row per pod. A window value is '-' when the kubelet did not refresh that counter between the two readings."""

    def val(sample, pod, name):
        return sample.get(pod, {}).get(name, (None, 0))

    def delta(pod, name):
        changes = _changes(first.get(pod, {}), second.get(pod, {}), name)
        return sum(value for value, _ in changes.values()) if changes else None

    def pct(part, whole, counts=False):
        if part is None or not whole or not 0 <= part <= whole:
            return "-"
        # in the window the counts are shown too: 1 throttled period out of 12 is "8%" and means very little
        return f"{100 * part / whole:.0f}%" + (f"（{part:.0f}/{whole:.0f}）" if counts else "")

    def num(x, fmt="{:.0f}"):
        return "-" if x is None else fmt.format(x)

    def age(seconds):
        if seconds is None:
            return "-"
        return f"{seconds / 60:.0f} 分钟" if seconds < 7200 else f"{seconds / 3600:.1f} 小时"

    rows = [
        (
            "| Pod | 已运行 | CPU 用量(m, 窗口) | CPU 上限(m) | 被限流周期占比(窗口) | 被限流周期占比(启动以来) | 内存(Mi) / 上限 | "
            "收包/发包(窗口) | 收丢包/发丢包(启动以来) | 收错误/发错误(启动以来) |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    intervals = {}
    for index, p in enumerate(sorted(pods, key=lambda p: p["name"]), 1):
        pod = p["name"]
        a, b = first.get(pod, {}), second.get(pod, {})
        usage = _changes(a, b, USAGE)
        cpu = None
        if usage and _cpu_members(a, USAGE, p) and _cpu_members(b, USAGE, p):
            cpu = sum(1000 * (n / s) for n, s in usage.values())
            if not math.isfinite(cpu):
                cpu = None
        d_thr = d_per = throttled = periods = None
        if _cfs(b) and _cpu_members(b, PERIODS, p):
            periods, throttled = b[PERIODS][0], b[THROTTLED][0]
            if _cfs(a) and _cpu_members(a, PERIODS, p):
                totals, hits = _changes(a, b, PERIODS), _changes(a, b, THROTTLED)
                if totals and hits.keys() == totals.keys() and all(hits[k][0] <= totals[k][0] for k in hits):
                    d_thr = sum(n for n, _ in hits.values())
                    d_per = sum(n for n, _ in totals.values())
                    if not legacy_window and index <= 32 and (span := _cfs_interval(a, b, totals)):
                        intervals.setdefault(span, []).append(str(index))
        mem = _working_set(a, b, p.get("containers"))
        rx = delta(pod, "container_network_receive_packets_total")
        tx = delta(pod, "container_network_transmit_packets_total")

        def g(name, key=pod):
            return val(second, key, name)[0]

        rows.append(
            f"| {pod} | {age(p.get('age_s'))} | {num(cpu)} | {num(p['cpu_limit_m'])} | "
            f"{pct(d_thr, d_per, counts=True)} | {pct(throttled, periods)} | "
            f"{num(mem / 1048576 if mem is not None else None)} / {num(p['mem_limit_mi'])} | {num(rx)}/{num(tx)} | "
            f"{num(g('container_network_receive_packets_dropped_total'))}/{num(g('container_network_transmit_packets_dropped_total'))} | "
            f"{num(g('container_network_receive_errors_total'))}/{num(g('container_network_transmit_errors_total'))} |"
        )
    # Reproduce archived text only for offline comparisons. The CLI always reports the actual wait.
    if legacy_window:
        rows.append(f"窗口 = 最近约 {window:.0f} 秒。")
    else:
        rows.append(f"采集等待合计约 {window:.0f} 秒。各指标独立刷新，不能从回包时间倒推采样区间。")
    rows[-1] += (
        "“-” 表示缺数、未刷新或两次读数不可比。"
        "被限流周期占比按 CFS 计数器计算，窗口一列括号里是“被限流的周期数/统计到的周期数”。"
        "这两个计数不包含每次暂停的时长，不能换算成单次请求的等待时间或上限。"
        "“启动以来”从容器启动算起，包含刚启动的那段时间。"
        "网络计数取自 Pod 自己的网卡（eth0），只统计到达这块网卡或由它发出的包。数据来源：节点 kubelet 的 cAdvisor。"
    )
    if intervals:
        rows.append("限流周期采样端点（UTC，按数据行从 1 起计，仅列前 32 行中可核对的区间，未列出即未知）")
        rows.extend(f"第 {'、'.join(indices)} 行  {span}" for span, indices in intervals.items())
    return "\n".join(rows)


def stale(pods: list[dict], first: dict, second: dict) -> list[str]:
    """Pods whose CPU counter the kubelet has not refreshed between the two readings."""
    result = []
    for pod in pods:
        name = pod["name"]
        for counter in (USAGE, PERIODS, THROTTLED):
            a = _series(first.get(name, {}), counter)
            b = _series(second.get(name, {}), counter)
            if any(ts and b.get(key, (0, 0))[1] <= ts for key, (_, ts) in a.items()):
                result.append(name)
                break
    return result


def list_pods(namespace: str) -> list[dict]:
    proc = subprocess.run(
        ["kubectl", "-n", namespace, "get", "pods", "-o", "json"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode:
        raise RuntimeError("cannot list pods")
    pods = []
    for item in json.loads(proc.stdout).get("items", []):
        limits = [(c.get("resources") or {}).get("limits") or {} for c in item["spec"]["containers"]]
        cpu = [cpu_m(l.get("cpu")) for l in limits]
        mem = [mem_mi(l.get("memory")) for l in limits]
        started = (item.get("status") or {}).get("startTime")
        try:
            age_s = (
                time.time() - calendar.timegm(time.strptime(started, "%Y-%m-%dT%H:%M:%SZ"))
                if started
                else None
            )
        except ValueError:
            age_s = None
        names = [container["name"] for container in item["spec"]["containers"]]
        identities = sorted(
            (x["name"], x.get("containerID"), x.get("restartCount"))
            for x in (item.get("status") or {}).get("containerStatuses") or []
        )
        pods.append(
            {
                "uid": item["metadata"].get("uid"),
                "instances": identities,
                "containers": names,
                "limited": [name for name, limit in zip(names, cpu) if limit],
                "name": item["metadata"]["name"],
                "host": (item.get("status") or {}).get("hostIP"),
                "age_s": age_s,
                "cpu_limit_m": sum(cpu) if cpu and all(c is not None for c in cpu) else None,
                "mem_limit_mi": sum(mem) if mem and all(m is not None for m in mem) else None,
            }
        )
    return pods


def scrape(host: str, token: str, timeout: float = 20) -> str:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # kind's kubelet serves a self-signed certificate
    req = urllib.request.Request(
        f"https://{host}:10250/metrics/cadvisor", headers={"Authorization": f"Bearer {token}"}
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx)
    )  # never through a proxy
    with opener.open(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--namespace", default="boutique")
    ap.add_argument("--window", type=float, default=15)
    ap.add_argument(
        "--extra",
        type=float,
        default=6,
        help="seconds to wait before reading again when a pod has no fresh reading (at most twice)",
    )
    args = ap.parse_args()
    # the tool passes whatever the model wrote, reduced to an integer: nothing or nonsense arrives as 0 and means the default
    if not math.isfinite(args.extra) or args.extra < 0:
        ap.error("extra must be a finite nonnegative wait")
    args.window = (
        15.0 if not math.isfinite(args.window) or args.window <= 0 else max(10.0, min(45.0, args.window))
    )
    token_file = os.environ.get("METRICS_TOKEN_FILE", "")
    if not token_file or not os.path.exists(token_file):
        print("指标不可用，未配置读取节点指标的凭证。")
        return 1
    try:
        with open(token_file, encoding="utf-8") as stream:
            token = stream.read().strip()
        if not token or len(token.split()) != 1:
            raise ValueError("invalid metrics token")
        pods = list_pods(args.namespace)
        hosts = sorted({p["host"] for p in pods if p["host"]})
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        print("指标不可用，无法读取凭证或列出 Pod。")
        return 1
    if not hosts:
        print(f"{args.namespace} 里没有正在运行的 Pod。")
        return 1
    try:

        def collect():
            snapshot = {}
            for host in hosts:
                active = {p["name"] for p in pods if p["host"] == host}
                sample = parse(scrape(host, token), args.namespace)
                snapshot.update({k: v for k, v in sample.items() if k in active})
            return snapshot

        first = collect()
        time.sleep(args.window)
        waited = args.window
        for attempt in range(
            3
        ):  # the kubelet refreshes each container on its own schedule (about every 10-15 s)
            second = collect()
            if attempt == 2 or not stale(pods, first, second):
                break
            time.sleep(args.extra)
            waited += args.extra
        latest = {p["name"]: p for p in list_pods(args.namespace)}
        for pod in pods:
            name = pod["name"]
            if name not in latest or any(
                pod.get(key) != latest[name].get(key)
                for key in ("uid", "instances", "host", "containers", "cpu_limit_m", "mem_limit_mi")
            ):
                first.pop(name, None)
                second.pop(name, None)
                pod.update(age_s=None, cpu_limit_m=None, mem_limit_mi=None)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"指标不可用，读取节点 kubelet 失败（{type(exc).__name__}）。")
        return 1
    print(f"命名空间 {args.namespace} 各 Pod 的资源指标\n")
    print(table(pods, first, second, waited))
    return 0


if __name__ == "__main__":
    sys.exit(main())
