"""Check that a scenario's injection produces the evidence its answer assumes — without running any agent.

For each scenario: verify healthy -> precheck -> inject -> confirm -> wait -> snapshot (admin view: pods, events,
recent logs of every component, the workload specs that matter) -> reset -> verify recovered.
The snapshot is what a diagnoser *could* see; compare it with the scenario's key_evidence and validate_note.

Safe for holdout scenarios: no diagnoser runs, so no holdout result is looked at.
Secrets are never read; log lines are scanned for the Redis password and redacted just in case.

  python scripts/validate_injection.py R01 R03 --settle 20
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from scripts.cfs_counters import _cpu_rate, _period_counts, _Unmeasured
from scripts.pod_metrics import PERIODS, THROTTLED, USAGE, parse
from triage.kube import KubectlRunner  # noqa: E402
from triage.lifecycle import EnvironmentError_, StepLog, load_scenarios, make_lifecycle  # noqa: E402
from triage.runner import cfg, load_dotenv, path_cfg  # noqa: E402

OUT = REPO / "results" / "validation"
THROTTLING_REVISION = 2


class _Scrape(dict):
    """Keep node provenance in memory only. Existing callers still receive a metric mapping."""

    def __init__(self):
        super().__init__()
        self.nodes = set()
        self.sources = {}
        self.issues = set()


def cadvisor(k: KubectlRunner, ns: str, by_container: bool = False) -> _Scrape:
    """{pod: {metric: (value, ts)}} for every pod of `ns`, read through the API server's node proxy with the admin
    account (the same numbers the agent's metrics tool shows; read-only). by_container: keyed "pod/container"."""
    nodes = k.run(["get", "nodes", "-o", "jsonpath={.items[*].metadata.name}"], timeout=20)
    out = _Scrape()
    if not nodes.ok or not nodes.stdout.strip():
        out.issues.add("node_list_unavailable")
        return out
    out.nodes.update(nodes.stdout.split())
    for node in sorted(out.nodes):
        res = k.run(["get", "--raw", f"/api/v1/nodes/{node}/proxy/metrics/cadvisor"], timeout=40)
        # A proxy can return an error page with a successful process exit. Check for
        # CPU samples on the whole node, even if our namespace has no pods there.
        if not res.ok or not any(name + "{" in res.stdout for name in (USAGE, PERIODS, THROTTLED)):
            out.issues.add("incomplete_node_scrape")
            continue
        for key, metrics in parse(res.stdout, ns, by_container=by_container).items():
            if key in out:
                out.sources[key] = None  # two nodes claim this key; neither is authoritative
            else:
                out[key], out.sources[key] = metrics, node
    return out


def throttling(first: dict, second: dict, wall: float) -> dict:
    """Sum per-series CPU rates and CFS counts across all replicas, never a partial sample.

    Keep wall for old callers. Elapsed wall time cannot prove a kubelet counter was refreshed.
    """
    issues = getattr(first, "issues", set()) | getattr(second, "issues", set())
    if getattr(first, "nodes", None) != getattr(second, "nodes", None):
        issues.add("node_set_changed")
    groups = defaultdict(list)
    for pod in sorted(first.keys() | second.keys()):
        pod_name, _, container = pod.partition("/")
        parts = pod_name.rsplit("-", 2)
        deployment = parts[0] if len(parts) == 3 else pod_name
        groups[deployment + (f"/{container}" if container else "")].append(pod)
    rows = {}
    for deployment, pods in sorted(groups.items()):
        problems = set(issues)
        rates, counts = [], []
        for pod in pods:
            if pod not in first or pod not in second:
                problems.add("missing_baseline" if pod not in first else "missing_followup")
                continue
            origins = [getattr(s, "sources", {}).get(pod, "") for s in (first, second)]
            if None in origins or origins[0] != origins[1]:
                problems.add("ambiguous_node" if None in origins else "node_changed")
                continue
            a, b = first[pod], second[pod]
            try:
                rates.append(_cpu_rate(a, b))
            except _Unmeasured as exc:
                problems.add(f"cpu_{exc}")
            try:
                counts.append(_period_counts(a, b))
            except _Unmeasured as exc:
                problems.add(f"cfs_{exc}")
        cpu = sum(rates) if not issues and len(rates) == len(pods) else None
        if cpu is not None and not math.isfinite(cpu):
            problems.add("cpu_invalid_rate")
            cpu = None
        ratio = share = None
        if not issues and len(counts) == len(pods):
            hits, total = map(sum, zip(*counts))
            ratio = f"{hits}/{total}"
            if total:
                share = hits / total
            else:
                problems.add("no_periods")
        rows[deployment] = {
            "revision": THROTTLING_REVISION, "cpu_m": round(cpu, 1) if cpu is not None else None,
            "throttled": ratio, "throttled_share": share,
            "coverage": {"replicas": len(pods), "cpu": len(rates), "cfs": len(counts)},
            "issues": sorted(problems),
        }
    return rows


def _coverage(sample):
    issues = sorted(getattr(sample, "issues", ()))
    if not sample and not issues:
        issues.append("no_samples")
    return {"nodes": len(sample.nodes) if hasattr(sample, "nodes") else None, "keys": len(sample), "issues": issues}


def record_throttling(record, first, second, wall, *, by_container=False):
    """Retain collection failures even if neither scrape yielded a single deployment row."""
    name = "throttling_by_container" if by_container else "throttling"
    record["throttling_revision"] = THROTTLING_REVISION
    record[name] = throttling(first, second, wall)
    record.setdefault("cadvisor", {})[name] = {"first": _coverage(first), "second": _coverage(second)}


def observe_throttling(k, ns, seconds, *, by_container):
    modes = (False, True) if by_container else (False,)
    first = {mode: cadvisor(k, ns, mode) for mode in modes}
    time.sleep(seconds)
    record = {}
    for mode in modes:
        record_throttling(record, first[mode], cadvisor(k, ns, mode), seconds, by_container=mode)
    return record


def format_throttling(rows):
    """Display missing values explicitly, including 0/0 in historical summaries."""
    if not rows:
        return "unavailable (no samples)"
    parts = []
    for name, row in rows.items():
        reasons = ", ".join(row.get("issues", []))
        if row.get("throttled_share") is None or row.get("throttled") in (None, "0/0"):
            parts.append(f"{name} unavailable ({reasons or 'no comparable periods'})")
        elif row["throttled_share"] > 0 or reasons:
            cpu = f"{row['cpu_m']}m" if row.get("cpu_m") is not None else "CPU unavailable"
            parts.append(f"{name} {row['throttled']} ({cpu})" + (f" [{reasons}]" if reasons else ""))
    return ", ".join(parts) or "none"


def snapshot(k: KubectlRunner, ns: str, secret_value: str | None,
             selectors: tuple[str, ...] = ("app=api", "app=worker", "app=redis")) -> dict:
    def run(args, timeout=30):
        res = k.run(["-n", ns, *args], timeout=timeout)
        text = res.stdout if res.ok else f"[error] {res.stderr.strip()[:300]}"
        if secret_value and secret_value in text:
            text = text.replace(secret_value, "<redacted>")
        return text

    snap = {
        "pods": run(["get", "pods", "-o", "wide"]),
        "events": run(["get", "events", "--sort-by=.lastTimestamp"]),
        "workloads": run(["get", "deploy,sts", "-o", "wide"]),
        "endpoints": run(["get", "endpointslices"]),
    }
    snap["services"] = run(["get", "services", "-o", "wide"])
    for sel in selectors:
        snap[f"logs {sel}"] = run(["logs", "-l", sel, "--tail=25", "--all-containers", "--prefix", "--max-log-requests=10"])
        snap[f"previous logs {sel}"] = run(["logs", "-l", sel, "--tail=15", "--previous", "--prefix", "--max-log-requests=10"])
    return snap


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="+")
    ap.add_argument("--settle", type=float, default=15, help="seconds to wait after confirm before the snapshot")
    ap.add_argument("--observe", type=float, default=0,
                    help="Online Boutique: keep the fault this many more seconds, then record how slow the frontend's requests "
                         "were since the confirm step began (count, share >= 180 ms, percentiles). A scenario without a "
                         "latency fault gives the baseline to compare with.")
    args = ap.parse_args()
    load_dotenv()
    ns = cfg("NAMESPACE", "tiktok-k8s-lab")
    admin = KubectlRunner(kubeconfig=path_cfg("ADMIN_KUBECONFIG"), context=cfg("ADMIN_CONTEXT"))
    pw_file = Path(cfg("LAB_K8S_DIR")).parent / ".local" / "redis-password.txt"
    secret = pw_file.read_text().strip() if pw_file.exists() else None
    OUT.mkdir(parents=True, exist_ok=True)
    cluster = (cfg("ADMIN_CONTEXT") or "").removeprefix("kind-")
    scenarios = {s["id"]: s for s in load_scenarios(split="all", source="all")}
    status = 0
    # "BG*" = every scenario whose id starts with BG
    ids = [i for a in args.ids for i in ([k for k in scenarios if k.startswith(a[:-1])] if a.endswith("*") else [a])]
    for sid in ids:
        sc = scenarios[sid]
        lc = make_lifecycle(sc, admin, ns, cfg("LAB_K8S_DIR"))
        boutique = sc.get("app") == "boutique"
        log = StepLog()
        record = {"scenario": sid, "cluster": cluster, "validate_note": sc.get("realism", {}).get("validate_note"),
                  "key_evidence": sc["answer"].get("key_evidence"), "confirmed": False}
        injected = False
        try:
            lc.verify_healthy(log)
            lc.precheck(sc, log)
            injected = True
            lc.inject(sc, log)
            try:
                lc.confirm(sc, log)
                record["confirmed"] = True
            except EnvironmentError_ as exc:
                record["confirm_error"] = str(exc)
            time.sleep(args.settle)
            if boutique and args.observe:
                if sc.get("bank"):
                    # Fourth bank: distinguish the sidecar from the service container.
                    record.update(observe_throttling(admin, lc.ns, args.observe, by_container=int(sc["bank"]) >= 4))
                else:
                    time.sleep(args.observe)
                t = sorted(lc.request_times({"selector": "app=frontend", "field": "http.resp.took_ms", "match": {"message": "request complete"}},
                                            since=getattr(lc, "confirm_since", None)))
                pick = lambda q: round(t[min(len(t) - 1, int(len(t) * q))]) if t else None  # noqa: E731
                record["latency_since_confirm"] = {"requests": len(t), "slow_180ms": sum(x >= 180 for x in t),
                                                   "share_slow": round(sum(x >= 180 for x in t) / len(t), 3) if t else None,
                                                   "p50": pick(0.5), "p90": pick(0.9), "p99": pick(0.99)}
            record["snapshot"] = (snapshot(admin, lc.ns, None, ("app=frontend", "app=checkoutservice", "app=cartservice",
                                                               "app=productcatalogservice", "app=redis-cart", "app=paymentservice",
                                                               "app=emailservice", "app=currencyservice", "app=recommendationservice"))
                                  if boutique else snapshot(admin, ns, secret))
            blob = json.dumps(record["snapshot"], ensure_ascii=False)
            record["key_evidence_seen"] = {e: (e in blob) for e in record["key_evidence"] or []}
        except EnvironmentError_ as exc:
            record["error"] = str(exc)
            status = 1
        finally:
            if injected:
                try:
                    lc.reset(sc, log)
                except EnvironmentError_ as exc:
                    record["reset_error"] = str(exc)
                    status = 2
            if boutique and "snapshot" in record:
                import re
                rows = record["snapshot"]["pods"].splitlines()[1:]
                record["pods_not_ready_or_restarted"] = [r.split()[0] for r in rows if not re.search(r"\s(\d+)/\1\s+Running\s+0\s", r)]
            record["steps"] = log.entries
            # the laptop's original cluster keeps the plain name; another cluster (docs/PARALLEL.md) gets its own file
            path = OUT / (f"{sid}.json" if cluster in ("", "tiktok-k8s-lab", "sg-prod-01") else f"{sid}@{cluster}.json")
            path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
            seen = record.get("key_evidence_seen", {})
            print(f"{sid}: confirmed={record['confirmed']} evidence={seen} reset_ok={'reset_error' not in record}"
                  + (f" latency={record['latency_since_confirm']}" if "latency_since_confirm" in record else "") + f" -> {path}")
            if "throttling" in record:
                print("    throttled: " + format_throttling(record["throttling"]))
            if "throttling_by_container" in record:
                print("    by container: " + format_throttling(record["throttling_by_container"]))
        if status == 2:
            print("reset failed; stopping so the next scenario does not start from a broken environment")
            break
    return status


if __name__ == "__main__":
    sys.exit(main())
