"""Tune Boutique CPU fault limits in an isolated lab with admin credentials.

    python scripts/sweep_cpu_limit.py --limits 40m,20m,10m --services cartservice

Consider only measured rows with a healthy stable application, successful probes and
a usable baseline. The frontend log ratio is contextual and may include concurrent
traffic. No scenario is rewritten. See docs/CPU_SWEEP.md for recovery limits.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from triage.cpu_sample import sample, verify_window
from triage.cpu_sweep import NS, Calibration, SweepError, cpu, main_container
from triage.holmes_io import parse_object
from triage.kube import KubectlRunner
from triage.runner import cfg, load_dotenv, path_cfg

HOME = f"/api/v1/namespaces/{NS}/services/frontend:80/proxy/"
PAGE = {"recommendationservice": HOME + "product/OLJCESPC7Z"}


def probe(runner, n=8, page=HOME):
    times = []
    for _ in range(n):
        start = time.monotonic()
        res = runner.run(["get", "--raw", page], 40)
        times.append(round(time.monotonic() - start, 2) if res.ok and not res.timed_out else -1.0)
        time.sleep(2)
    return times


def slow_share(runner, start):
    seconds = max(1, math.ceil(time.monotonic() - start))
    # With a selector, kubectl defaults to ten lines per pod without --tail=-1.
    res = runner.run(
        ["-n", NS, "logs", "-l", "app=frontend", "-c", "server", "--tail=-1", f"--since={seconds}s"], 40
    )
    if not res.ok or res.timed_out:
        return "unknown"
    values = []
    for line in res.stdout.splitlines():
        try:
            event = parse_object(line)
        except (ValueError, RecursionError, OverflowError):
            if "http.resp.took_ms" in line or "request complete" in line:
                return "unknown"
            continue
        if event.get("message") != "request complete":
            continue
        duration = event.get("http.resp.took_ms")
        if type(duration) not in (int, float) or not 0 <= duration < math.inf:
            return "unknown"
        values.append(duration)
    return f"{sum(ms >= 110 for ms in values)}/{len(values)}" if values else "unknown"


def _baseline(runner, page, n, title):
    start = time.monotonic()
    times = probe(runner, n, page)
    print(title, times, "frontend slow/all", slow_share(runner, start), flush=True)
    if any(t < 0 for t in times):
        raise SweepError("failed baseline or recovery probe")


def sweep(runner, services, limits, settle):
    if (
        not services
        or len(set(services)) != len(services)
        or not limits
        or not math.isfinite(settle)
        or settle < 0
    ):
        raise SweepError("expected distinct services, limits and a finite nonnegative settle time")
    for name in services:
        main_container(name)
    levels = [cpu(limit) for limit in limits]
    _baseline(runner, HOME, 5, "baseline home page:")
    if "recommendationservice" in services:
        _baseline(runner, PAGE["recommendationservice"], 5, "baseline product page:")
    missing = []
    for name in services:
        valid = 0
        with Calibration(runner, name) as job:
            print(name, job.name, "original limit/request", "/".join(job.original.values), flush=True)
            for limit in levels:
                if not job.try_level(limit):
                    print(name, limit, "excluded incomplete rollout, original settings confirmed", flush=True)
                    continue
                start = time.monotonic()
                time.sleep(settle)
                before = sample(job)
                if not before.eligible():
                    print(name, limit, "excluded before probes", before.describe(), flush=True)
                    continue
                times = probe(runner, page=PAGE.get(name, HOME))
                after = sample(job)
                stable = verify_window(before, after)
                failed = sum(t < 0 for t in times)
                share = slow_share(runner, start)
                usable = stable and not failed
                valid += int(usable)
                print(
                    name,
                    limit,
                    "measured" if usable else "excluded",
                    after.describe(),
                    "failed",
                    f"{failed}/{len(times)}",
                    "median_s",
                    statistics.median(times) if usable else "unknown",
                    "frontend slow/all",
                    share,
                    "timings_s",
                    times,
                    flush=True,
                )
        print(name, "original CPU settings confirmed", flush=True)
        if not valid:
            missing.append(name)
            print(name, "no eligible samples", file=sys.stderr, flush=True)
    _baseline(runner, HOME, 3, "after reset:")
    return missing


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--limits", default="40m,20m,10m,5m,3m")
    ap.add_argument(
        "--services",
        default="productcatalogservice,currencyservice,cartservice,recommendationservice,redis-cart",
    )
    ap.add_argument("--settle", type=float, default=30)
    args = ap.parse_args(argv)
    load_dotenv()
    context = cfg("ADMIN_CONTEXT")
    if not context.strip():
        ap.error("missing ADMIN_CONTEXT")
    runner = KubectlRunner(kubeconfig=path_cfg("ADMIN_KUBECONFIG"), context=context)
    try:
        missing = sweep(runner, args.services.split(","), args.limits.split(","), args.settle)
    except SweepError as exc:
        print(f"Calibration stopped. {exc}", file=sys.stderr)
        return 1
    except (UnicodeError, OSError):
        print("Calibration stopped. Could not run kubectl or read its output.", file=sys.stderr)
        return 1
    return 3 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
