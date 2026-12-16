"""Environment lifecycle, run with ADMIN credentials only:
verify healthy -> precheck -> inject -> confirm fault is active -> (diagnose elsewhere) -> reset -> verify recovered.

Nothing here is visible to the diagnoser. Scenario ids, inject steps and answers never leave this module
and triage.grader.
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

from triage import boutique_noise, holmes_io
from triage.boutique import AMBIENT_DEPLOYMENTS, BOUTIQUE_DEPLOYMENTS
from triage.kube import resource_present

REPO = Path(__file__).resolve().parent.parent
SCENARIO_FILE = REPO / "scenarios" / "scenarios.yaml"
BOUTIQUE_FILE = REPO / "scenarios" / "boutique.yaml"  # Online Boutique scenarios (app: boutique); never part of "handwritten"


def load_boutique(generated: bool = False, hard: bool = False) -> list[dict]:
    """Hand-written Online Boutique scenarios (B..), the generated pool (BG.., boutique/make_scenarios.py),
    or the harder set (BH.., boutique/make_hard_scenarios.py: double faults, decoys, packet loss)."""
    path = BOUTIQUE_FILE.with_name("boutique_hard.yaml" if hard else "boutique_gen.yaml") if generated or hard else BOUTIQUE_FILE
    items = yaml.safe_load(path.read_text(encoding="utf-8"))["scenarios"] if path.exists() else []
    test = BOUTIQUE_FILE.with_name("boutique_test.yaml")   # BT..: the set SOPs are tested on, never written from
    if hard and test.exists():
        items = items + yaml.safe_load(test.read_text(encoding="utf-8"))["scenarios"]
    return items


def load_boutique_v2() -> list[dict]:
    """The second bank (boutique/make_hard_scenarios.py): CL = learning, CV = validation, CT = test. Told apart by `pool`."""
    path = BOUTIQUE_FILE.with_name("boutique_v2.yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))["scenarios"] if path.exists() else []


def load_boutique_v3() -> list[dict]:
    """The third bank (boutique/make_v3_scenarios.py): EL = learning, EV = validation, ET = test. Told apart by `pool`."""
    path = BOUTIQUE_FILE.with_name("boutique_v3.yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))["scenarios"] if path.exists() else []


def load_boutique_v4() -> list[dict]:
    """The fourth bank (boutique/make_v4_scenarios.py): FL = learning, FV = validation, FT = test. Told apart by `pool`."""
    path = BOUTIQUE_FILE.with_name("boutique_v4.yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))["scenarios"] if path.exists() else []


def load_noises(ids: list[str] | None = None, path: Path | None = None) -> list[dict]:
    """Ambient noise definitions (scenarios/noise.yaml), in the order asked for; unknown ids are an error."""
    if ids == []:
        return []
    try:
        doc = yaml.safe_load((path or REPO / "scenarios" / "noise.yaml").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError, RecursionError):
        raise ValueError("cannot read noise catalog") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("noises"), list):
        raise ValueError("expected a noise catalog")  # noqa: TRY004 - malformed file contents
    items = {}
    for noise in doc["noises"]:
        name = noise.get("id") if isinstance(noise, dict) else None
        if not isinstance(name, str) or not name.strip() or name in items:
            raise ValueError("invalid or duplicate noise id")
        items[name] = noise
    if ids is None:
        return list(items.values())
    missing = [i for i in ids if i not in items]
    if missing:
        raise ValueError(f"unknown noise ids: {missing} (known: {sorted(items)})")
    return [items[i] for i in ids]


def load_scenarios(path: Path = SCENARIO_FILE, split: str | None = None, ids: list[str] | None = None,
                   source: str = "handwritten", max_per_template: int | None = None) -> list[dict]:
    """source: handwritten | generated | all. Generated ones come from scenarios/templates.yaml."""
    items = []
    if source in ("handwritten", "all"):
        items += yaml.safe_load(Path(path).read_text(encoding="utf-8"))["scenarios"]
    if source in ("generated", "all"):
        from triage.generator import expand
        items += expand(max_per_template=max_per_template)
    if source == "all":
        items += load_boutique() + load_boutique(generated=True) + load_boutique(hard=True) + load_boutique_v2() + load_boutique_v3() + load_boutique_v4()
    if ids:
        source_ids = {s["id"] for s in items}
        missing = set(ids) - source_ids
        if missing and source != "all":  # allow `--scenario G-...` without remembering --source
            from triage.generator import expand
            items += [s for s in expand() if s["id"] in missing]
    if split and split != "all":
        items = [s for s in items if s["split"] == split]
    if ids:
        wanted = set(ids)
        items = [s for s in items if s["id"] in wanted]
    return items


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class StepLog:
    entries: list[dict] = field(default_factory=list)

    def add(self, phase: str, ok: bool, detail: str = "", seconds: float = 0.0) -> None:
        self.entries.append({"phase": phase, "ok": ok, "detail": detail[:500], "seconds": round(seconds, 2)})


class EnvironmentError_(Exception):
    """Environment failure: recorded separately and never counted against the diagnoser."""


class Lifecycle:
    def __init__(self, admin_runner, namespace: str, lab_k8s_dir: str, poll_interval: float = 3.0,
                 fresh_pods: bool = True, rollout_timeout: int = 180):
        self.k = admin_runner
        self.ns = namespace
        self.vars = {"ns": namespace, "lab_k8s": str(lab_k8s_dir), "lab": str(Path(lab_k8s_dir).parent), "repo": str(REPO)}
        self.poll = poll_interval
        self.fresh_pods = fresh_pods
        self.rollout_timeout = rollout_timeout
        self._preparing = False

    # ---- public phases ----
    def verify_healthy(self, log: StepLog, phase: str = "verify_healthy", wait_s: float = 90.0) -> None:
        """Polls, because old pods may still be terminating right after a rollout."""
        started = time.monotonic()
        while True:
            problems = self.health_problems()
            if not problems or time.monotonic() - started >= wait_s:
                break
            time.sleep(self.poll)
        log.add(phase, not problems, "; ".join(problems) or "healthy", time.monotonic() - started)
        if problems:
            raise EnvironmentError_(f"{phase}: " + "; ".join(problems))

    def precheck(self, scenario: dict, log: StepLog) -> None:
        for check in scenario.get("precheck", []) or []:
            ok, detail = self._check(check)
            log.add("precheck", ok, detail)
            if not ok:
                raise EnvironmentError_(f"precheck failed: {detail}")

    def inject(self, scenario: dict, log: StepLog, noises: list[dict] | None = None) -> str:
        """Returns the UTC timestamp just before injection (used to filter stale events).

        Old events are deleted first: Kubernetes keeps events for about an hour, and an agent that reads events
        without our time filter (HolmesGPT) would otherwise see earlier runs of the same fault (ISSUES E-016)."""
        self._preparing = True
        res = self._run(["-n", self.ns, "delete", "events", "--all"], 60)
        log.add("clear_events", res.ok, "" if res.ok else "could not clear historical events")
        if not res.ok:
            raise EnvironmentError_("could not clear historical events")
        # Only a verified, explicit desired replica count of zero permits pruning.
        try:
            replicasets = self._inventory("replicasets")
            stale = []
            for name, item in replicasets.items():
                count = item["spec"].get("replicas")
                if type(count) is not int or count < 0:
                    raise EnvironmentError_("invalid ReplicaSet replica count")
                if count == 0:
                    stale.append(name)
            if stale:
                res = self._run(["-n", self.ns, "delete", "replicaset", *stale], 60)
                if not res.ok:
                    raise EnvironmentError_("could not clear ReplicaSet history")
                log.add("prune_history", True, f"{len(stale)} old replicasets")
        except EnvironmentError_ as exc:
            log.add("prune_history", False, str(exc))
            raise
        self._preparing = False
        since = utc_now_iso()
        # Ambient noise goes in after the clean-up (so its events survive) and before the fault.
        self._apply_noises(noises, log)
        for step in scenario.get("inject", []) or []:
            self._kubectl_step(step, log, "inject")
        return since

    def _apply_noises(self, noises, log):
        for noise in noises or []:
            for step in noise.get("apply", []) or []:
                self._kubectl_step(step, log, f"noise:{noise['id']}")

    def confirm(self, scenario: dict, log: StepLog) -> None:
        spec = scenario.get("confirm") or {"timeout_s": 10, "checks": [{"type": "always"}]}
        deadline = time.monotonic() + float(spec.get("timeout_s", 60))
        started = time.monotonic()
        # checks marked since_confirm only count what happened from here on (after every inject step)
        self.confirm_since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        last = ""
        while True:
            results = [self._check(c) for c in spec.get("checks", [])]
            if all(ok for ok, _ in results):
                log.add("confirm", True, "; ".join(d for _, d in results), time.monotonic() - started)
                return
            last = "; ".join(d for ok, d in results if not ok)
            if time.monotonic() >= deadline:
                log.add("confirm", False, last, time.monotonic() - started)
                # optional diagnostics (kubectl argument lists) so a failed injection can be explained afterwards
                for args in spec.get("debug_on_fail", []) or []:
                    res = self._run([str(x).replace("{ns}", self.ns) for x in args], 30)
                    log.add("confirm_debug", res.ok, (res.stdout + res.stderr).strip()[-600:])
                    last += f" | {' '.join(map(str, args[-3:]))}: {(res.stdout + res.stderr).strip()[-300:]}"
                raise EnvironmentError_(f"fault did not take effect: {last}")
            time.sleep(self.poll)

    def reset(self, scenario: dict, log: StepLog, noises: list[dict] | None = None) -> None:
        if self._preparing:
            log.add("reset", True, "preparation stopped before noise or fault injection")
            self.verify_healthy(log, phase="verify_recovered")
            return
        started = time.monotonic()
        errors = []
        for noise in noises or []:
            for step in noise.get("remove", []) or []:
                try:
                    self._kubectl_step(step, log, f"noise_remove:{noise['id']}")
                except EnvironmentError_:
                    errors.append("noise removal failed")
        self._finish_reset(scenario, log, started, errors, ("deployment/api", "deployment/worker", "statefulset/redis"))

    def _finish_reset(self, scenario, log, started, errors, targets, *, noise_failed=False):
        """Attempt all repairs and verify application health even if a repair already failed."""
        for index, step in enumerate(scenario.get("reset", []) or [], 1):
            try:
                self._kubectl_step(step, log, "reset")
            except EnvironmentError_:
                errors.append(f"reset step {index} failed")
        if self.fresh_pods:
            res = self._run(["-n", self.ns, "rollout", "restart", "deployment/api", "deployment/worker"], 60)
            if not res.ok:
                errors.append("lab workload restart failed")
        for target in targets:
            res = self._run(["-n", self.ns, "rollout", "status", target, f"--timeout={self.rollout_timeout}s"],
                            self.rollout_timeout + 10)
            if not res.ok:
                errors.append(f"rollout {target} failed")
        log.add("reset", not errors, "; ".join(errors) or "reset steps applied", time.monotonic() - started)
        self.verify_healthy(log, phase="verify_recovered")
        if errors:
            label = "Boutique noise cleanup incomplete" if noise_failed else "reset incomplete"
            raise EnvironmentError_(f"{label}: " + "; ".join(errors))

    def health_problems(self) -> list[str]:
        problems = []
        expected = {("Deployment", "api"): 2, ("Deployment", "worker"): 1, ("StatefulSet", "redis"): 1}
        data = self._json(["-n", self.ns, "get", "deployments,statefulsets,pods"])
        if data is None:
            return ["cannot read namespace with admin credentials"]
        seen = {}
        for item in data.get("items", []):
            kind, name = item.get("kind"), item["metadata"]["name"]
            if kind in ("Deployment", "StatefulSet"):
                seen[(kind, name)] = item.get("status", {}).get("readyReplicas", 0) or 0
            elif kind == "Pod":
                # Ambient-noise pods (scenarios/noise.yaml) are not part of the app. Their label must look like an
                # ordinary one: the agent reads labels, and "triage/noise" told it they were noise (ISSUES E-018).
                if (item["metadata"].get("labels") or {}).get("app.kubernetes.io/part-of") == "ops-tooling":
                    continue
                if item["metadata"].get("deletionTimestamp"):
                    problems.append(f"pod {name} terminating")
                    continue
                for cs in item.get("status", {}).get("containerStatuses", []) or []:
                    if not cs.get("ready"):
                        problems.append(f"pod {name} not ready")
                    if "waiting" in (cs.get("state") or {}):
                        problems.append(f"pod {name} waiting {cs['state']['waiting'].get('reason')}")
        for key, want in expected.items():
            if seen.get(key, 0) < want:
                problems.append(f"{key[0]}/{key[1]} ready {seen.get(key, 0)}/{want}")
        cm = self._json(["-n", self.ns, "get", "configmap", "redis-config"])
        conf = ((cm or {}).get("data") or {}).get("redis.conf", "")
        if "maxmemory 192mb" not in conf or "requirepass" in conf:
            problems.append("configmap redis-config differs from baseline (maxmemory / requirepass)")
        app_cfg = ((self._json(["-n", self.ns, "get", "configmap", "app-config"]) or {}).get("data") or {})
        if app_cfg.get("KEY_PREFIX") != "tiktok-lab":
            problems.append("configmap app-config KEY_PREFIX differs from baseline")
        svc = (self._json(["-n", self.ns, "get", "service", "redis"]) or {}).get("spec") or {}
        if svc.get("selector") != {"app": "redis"} or [p.get("targetPort") for p in svc.get("ports", [])] != ["redis"]:
            problems.append("service redis selector/targetPort differs from baseline")
        sts = self._json(["-n", self.ns, "get", "statefulset", "redis"]) or {}
        rc = ((sts.get("spec") or {}).get("template", {}).get("spec", {}).get("containers") or [{}])[0]
        mounts = {m.get("name"): m.get("mountPath") for m in rc.get("volumeMounts", []) or []}
        if mounts.get("data") != "/data":
            problems.append("statefulset redis data volume not mounted at /data")
        if ((rc.get("resources") or {}).get("limits") or {}).get("cpu") not in ("1", "1000m"):
            problems.append("statefulset redis cpu limit differs from baseline")
        # key names only (the go-template never prints values)
        keys = self._run(["-n", self.ns, "get", "secret", "redis-auth", "-o",
                          "go-template={{range $k, $v := .data}}{{$k}} {{end}}"], 20)
        if not keys.ok or set(keys.stdout.split()) != {"password", "redis-auth.conf"}:
            problems.append("secret redis-auth keys differ from baseline (password, redis-auth.conf)")
        endpoint_count = self._endpoints_ready("api")
        if endpoint_count is None:
            problems.append("cannot confirm service api endpoints")
        elif endpoint_count < 2:
            problems.append("service api has fewer than 2 ready endpoints")
        feature = resource_present(self._run, "namespace", "rec-feature")
        if feature is None:
            problems.append("cannot confirm absence of namespace rec-feature")
        elif feature:
            problems.append("namespace rec-feature still exists")
        return problems

    # ---- checks ----
    def _check(self, check: dict) -> tuple[bool, str]:
        kind = check["type"]
        ns = check.get("namespace", self.ns)
        if kind == "always":
            return True, "always"
        if kind == "jsonpath_equals":
            res = self._run(["-n", ns, "get", check["resource"], "-o", f"jsonpath={check['path']}"], 20)
            return res.ok and res.stdout.strip() == str(check["value"]), f"{check['resource']} {check['path']}={res.stdout.strip()!r}"
        if kind == "service_endpoints_empty":
            n = self._endpoints_ready(check["service"], ns)
            if n is None:
                return False, "cannot determine endpoint readiness"
            return n == 0, f"service {check['service']} ready endpoints={n}"
        if kind == "http_probe":
            # GET through the API server's service proxy (no port-forward needed). expect: ok | fail;
            # min_seconds: the request must also take at least this long (latency faults).
            path = f"/api/v1/namespaces/{ns}/services/{check.get('service', 'frontend')}:{check.get('port', 80)}/proxy{check.get('path', '/')}"
            # repeat: take the median of several requests, so one slow request right after a restart does not count
            times, last = [], None
            for i in range(int(check.get("repeat", 1))):
                if i:
                    time.sleep(1.5)
                started = time.monotonic()
                last = self._run(["get", "--raw", path], 40)
                times.append(time.monotonic() - started)
                if not last.ok:
                    break
            res, took = last, sorted(times)[len(times) // 2]
            if check.get("expect", "ok") == "fail":
                # A client, transport or authorization failure does not demonstrate this symptom.
                lines = res.stderr.strip().splitlines()
                match = re.fullmatch(r"Error from server \((InternalError|ServiceUnavailable)\)(?:: .*)?",
                                     lines[-1] if lines else "")
                observed = (not res.ok and not res.timed_out and res.code == 1 and match is not None
                            and all(line.startswith("Warning: ") for line in lines[:-1]))
                reason = match[1] if observed else "unconfirmed"
                return observed, f"GET {check.get('path', '/')} service proxy failure={reason}"
            ok = res.ok and check.get("contains", "") in res.stdout and took >= float(check.get("min_seconds", 0))
            return ok, (f"GET {check.get('path', '/')} ok={res.ok} median={took:.2f}s of {[round(x, 2) for x in times]} "
                        f"(need >= {check.get('min_seconds', 0)}s)")
        if kind == "slow_requests":
            # api request-log lines (image v3+) whose elapsed_ms is at least min_ms; needs at least `count` of them
            # since_confirm: only requests logged after the confirm step began. Without it, slow requests from
            # before the fault (a restart, a caller reconnecting after a scale-down) count as the fault's effect.
            since = getattr(self, "confirm_since", None) if check.get("since_confirm") else None
            times = self.request_times(check, ns, since)
            slow = sum(t >= float(check["min_ms"]) for t in times)
            return slow >= int(check.get("count", 5)), (f"{slow}/{len(times)} requests >= {check['min_ms']} ms"
                                                        + (f" since {since}" if since else ""))
        if kind == "logs_contain":
            res = self._run(["-n", ns, "logs", "-l", check["selector"], "--tail=200", "--all-containers",
                             "--prefix", "--max-log-requests=10"], 30)
            found = res.ok and check["text"] in res.stdout
            return found, f"logs({check['selector']}) contain {check['text']!r}: {found}"
        pods = self._json(["-n", ns, "get", "pods", "-l", check["selector"]])
        statuses = [cs for p in (pods or {}).get("items", []) for cs in p.get("status", {}).get("containerStatuses", []) or []]
        if kind == "pod_waiting_reason":
            reasons = {(cs.get("state") or {}).get("waiting", {}).get("reason") for cs in statuses}
            ok = bool(reasons & set(check["reasons"]))
            return ok, f"waiting reasons {sorted(r for r in reasons if r)}"
        if kind == "pod_restart_count_at_least":
            top = max((cs.get("restartCount", 0) for cs in statuses), default=0)
            return top >= int(check["count"]), f"max restarts {top}"
        if kind == "pod_not_ready":
            # a running container that is not ready (readiness failing), as opposed to crashing/waiting
            running_unready = [cs for cs in statuses if "running" in (cs.get("state") or {}) and not cs.get("ready")]
            return bool(running_unready), f"running-but-unready containers {len(running_unready)}"
        if kind == "pod_last_terminated_reason":
            reasons = {(cs.get("lastState") or {}).get("terminated", {}).get("reason") for cs in statuses}
            return check["reason"] in reasons, f"last terminated reasons {sorted(r for r in reasons if r)}"
        return False, f"unknown check {kind}"

    # ---- helpers ----
    def request_times(self, check: dict, ns: str | None = None, since: str | None = None) -> list[float]:
        """Elapsed times (ms) from a JSON request log. Default: the lab api's log; `match` + `field` adapt it."""
        window = [f"--since-time={since}", "--tail=-1"] if since else ["--tail=600"]
        res = self._run(["-n", ns or self.ns, "logs", "-l", check.get("selector", "app=api"), *window, "--max-log-requests=10"], 30)
        if not res.ok:
            return []
        times = []
        match = check.get("match") or {"phase": "request"}
        for line in res.stdout.splitlines():
            try:
                rec = holmes_io.parse_object(line)
                if any(rec.get(k) != v for k, v in match.items()):
                    continue
                value = rec.get(check.get("field", "elapsed_ms"))
                if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                    continue
                elapsed = float(value)
            except (OverflowError, ValueError, RecursionError):
                continue
            if math.isfinite(elapsed) and elapsed >= 0:
                times.append(elapsed)
        return times

    def _render(self, value: str) -> str:
        for k, v in self.vars.items():
            value = value.replace("{" + k + "}", v)
        return value

    def _kubectl_step(self, step: dict, log: StepLog, phase: str) -> None:
        if "sleep" in step:
            time.sleep(float(step["sleep"]))
            return
        args = [self._render(a) for a in step["kubectl"]]
        started = time.monotonic()
        res = self._run(args, 150)
        log.add(phase, res.ok, " ".join(args[:6]) + (f" -> {res.stderr.strip()[:200]}" if not res.ok else ""),
                time.monotonic() - started)
        if not res.ok:
            raise EnvironmentError_(f"{phase} step failed: {res.stderr.strip()[:300]}")

    def _run(self, args: list[str], timeout: float):
        return self.k.run(args, timeout=timeout)

    def _json(self, args: list[str]):
        res = self._run([*args, "-o", "json"], 30)
        if not res.ok:
            return None
        try:
            return holmes_io.parse_object(res.stdout)
        except (ValueError, RecursionError):
            return None

    def _inventory(self, resource):
        data = self._json(["-n", self.ns, "get", resource])
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise EnvironmentError_(f"cannot read {resource} inventory")
        kind = {"deployments": "Deployment", "replicasets": "ReplicaSet"}[resource]
        result = {}
        for item in data["items"]:
            meta = item.get("metadata") if isinstance(item, dict) else None
            name = meta.get("name") if isinstance(meta, dict) else None
            if (not isinstance(name, str) or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", name)
                    or name in result or not isinstance(item.get("spec"), dict)
                    or item.get("kind", kind) != kind or meta.get("namespace", self.ns) != self.ns):
                raise EnvironmentError_(f"invalid {resource} inventory")
            result[name] = item
        return result

    def _endpoints_ready(self, service: str, ns: str | None = None) -> int | None:
        """Unknown is insufficient evidence both for an outage and for resuming a healthy experiment."""
        namespace = ns or self.ns
        label = "kubernetes.io/service-name"
        data = self._json(["-n", namespace, "get", "endpointslices", "-l", f"{label}={service}"])
        if data is None or not isinstance(data.get("items"), list):
            return None
        count = 0
        for item in data["items"]:
            if not isinstance(item, dict) or not isinstance(item.get("endpoints"), list):
                return None
            meta = item.get("metadata", {})
            if (item.get("kind", "EndpointSlice") != "EndpointSlice" or not isinstance(meta, dict)
                    or meta.get("namespace", namespace) != namespace or not isinstance(meta.get("labels", {}), dict)
                    or meta.get("labels", {}).get(label, service) != service):
                return None
            for endpoint in item["endpoints"]:
                conditions = endpoint.get("conditions") if isinstance(endpoint, dict) else None
                if not isinstance(conditions, dict) or type(conditions.get("ready")) is not bool:
                    return None
                count += int(conditions["ready"])
        return count


# Fourth bank: background workloads that run in the namespace during every bank-4 run (docs/V4.md). Removed before runs
# of the older banks, which were measured without them.
AMBIENT_MANIFEST = REPO / "boutique" / "ambient-v4.yaml"


def _has_restart_annotation(dep):
    node = dep["spec"]
    for key in ("template", "metadata", "annotations"):
        node = node.get(key, {})
        if not isinstance(node, dict):
            raise EnvironmentError_("invalid deployment annotations")
    return "kubectl.kubernetes.io/restartedAt" in node


class BoutiqueLifecycle(Lifecycle):
    """Online Boutique v0.10.3 in the namespace `boutique` (scripts/Setup-Boutique.ps1). Same phases as the lab app;
    only the definition of "healthy" and the wait after reset differ. Nothing is restarted on reset beyond what the
    scenario's own reset steps do."""

    def __init__(self, admin_runner, lab_k8s_dir: str, poll_interval: float = 3.0, rollout_timeout: int = 240):
        super().__init__(admin_runner, "boutique", lab_k8s_dir, poll_interval, fresh_pods=False, rollout_timeout=rollout_timeout)
        self._noise_scope = None
        self._noise_rejected = False

    def verify_healthy(self, log: StepLog, phase: str = "verify_healthy", wait_s: float = 240.0) -> None:
        super().verify_healthy(log, phase, wait_s)
        # how long the home page takes when nothing is wrong: the latency scenarios are judged against this
        ok, detail = self._check({"type": "http_probe", "path": "/"})
        log.add("home_latency", ok, detail if ok else "home latency probe failed")
        if not ok:
            raise EnvironmentError_("home latency probe failed")

    def reset(self, scenario: dict, log: StepLog, noises: list[dict] | None = None) -> None:
        if self._noise_rejected:
            # The pilot resets on injection exceptions, even a read-only preflight refusal.
            log.add("reset", True, "noise preflight stopped before injection")
            return
        started = time.monotonic()
        if self._preparing:
            # The pilot also calls reset when preparation fails. At this point no noise or fault was attempted.
            self._noise_scope = None
            log.add("reset", True, "preparation stopped before noise or fault injection")
            self.verify_healthy(log, phase="verify_recovered")
            return
        cleanup = self._noise_scope.close(self._run, log) if self._noise_scope else []
        if not cleanup:
            self._noise_scope = None
        names = BOUTIQUE_DEPLOYMENTS
        if int(scenario.get("bank") or 0) >= 4:
            names += AMBIENT_DEPLOYMENTS
        self._finish_reset(scenario, log, started, list(cleanup), [f"deployment/{name}" for name in names],
                           noise_failed=bool(cleanup))

    def _apply_noises(self, noises, log):
        if self._noise_scope:
            try:
                self._noise_scope.start(self._run, self._kubectl_step, log)
            except boutique_noise.NoiseError as exc:
                raise EnvironmentError_(str(exc)) from exc

    def inject(self, scenario: dict, log: StepLog, noises: list[dict] | None = None) -> str:
        if self._noise_scope is not None:
            raise EnvironmentError_("reset the previous Boutique noise before a new injection")
        self._noise_rejected = bool(noises)
        if noises:
            try:
                self._noise_scope = boutique_noise.Scope.prepare(REPO, noises, self._run)
            except boutique_noise.NoiseError as exc:
                log.add("noise_preflight", False, str(exc))
                raise EnvironmentError_(str(exc)) from exc
            self._noise_rejected = False
        self._preparing = True
        self.clean_slate(log, scenario)
        # Third bank: normal traffic between the fresh pods and the fault, so the logs hold a healthy baseline and the
        # start-up noise of the fresh pods (cold caches, refused connections) is minutes old, not seconds.
        settle = float(scenario.get("settle_s") or 0)
        if settle:
            time.sleep(settle)
            log.add("settle", True, f"{settle:.0f}s of healthy traffic before the fault", settle)
        return super().inject(scenario, log, noises)

    def clean_slate(self, log: StepLog, scenario: dict | None = None) -> None:
        """Remove what earlier runs left behind, so the agent only sees this run's fault (ISSUES E-021).
        Pods keep their logs until they are replaced, and HolmesGPT reads an hour of them: errors from the
        previous scenario were being reported as the cause of the next one. Also removed: the restartedAt
        annotation of earlier `rollout restart`s and the managedFields entries that timestamp earlier patches."""
        self._preparing = True
        started = time.monotonic()
        notes = []
        bank = int((scenario or {}).get("bank") or 0)

        def require(args, timeout, action):
            if not self._run(args, timeout).ok:
                raise EnvironmentError_(f"clean_slate failed: {action}")

        try:
            if bank >= 4:
                require(["apply", "-f", str(AMBIENT_MANIFEST)], 90, "apply background workloads")
                notes.append("background workloads applied")
            deps = self._inventory("deployments")
            if not set(BOUTIQUE_DEPLOYMENTS).issubset(deps):
                raise EnvironmentError_("clean_slate failed: missing core deployments")
            ambient = set(AMBIENT_DEPLOYMENTS)
            if bank >= 4 and not ambient.issubset(deps):
                raise EnvironmentError_("clean_slate failed: missing background deployments")
            if bank < 4 and ambient.intersection(deps):
                require(["delete", "-f", str(AMBIENT_MANIFEST), "--ignore-not-found", "--wait=true",
                         "--timeout=90s"], 120, "remove background workloads")
                notes.append("background workloads removed")
                for name in ambient:
                    deps.pop(name, None)
            for name, dep in deps.items():
                if _has_restart_annotation(dep):
                    require(["-n", self.ns, "patch", "deployment", name, "--type=json", "-p",
                             '[{"op":"remove","path":"/spec/template/metadata/annotations/kubectl.kubernetes.io~1restartedAt"}]'],
                            30, f"clear restart annotation on {name}")
                    notes.append(f"restartedAt removed from {name}")
            # Since bank 3 the last-applied annotation must not reveal which spec was edited by hand.
            if bank >= 3:
                for kind in ("deployments", "services"):
                    require(["-n", self.ns, "annotate", kind, "--all",
                             "kubectl.kubernetes.io/last-applied-configuration-"], 60, f"clear last-applied on {kind}")
                    notes.append(f"last-applied removed from {kind}")
            targets = [f"deployment/{n}" for n in BOUTIQUE_DEPLOYMENTS]
            for target in [*targets, "service/productcatalogservice", "service/redis-cart"]:
                require(["-n", self.ns, "patch", target, "--type=merge", "-p",
                         '{"metadata":{"managedFields":[{}]}}'], 30, f"clear managed fields on {target}")
            require(["-n", self.ns, "delete", "pods", "--all", "--wait=true", "--timeout=120s"], 150,
                    "replace pods")
            for name in BOUTIQUE_DEPLOYMENTS + (AMBIENT_DEPLOYMENTS if bank >= 4 else ()):
                require(["-n", self.ns, "rollout", "status", f"deployment/{name}", f"--timeout={self.rollout_timeout}s"],
                        self.rollout_timeout + 10, f"rollout {name}")
        except EnvironmentError_ as exc:
            log.add("clean_slate", False, str(exc), time.monotonic() - started)
            raise
        log.add("clean_slate", True, "; ".join(notes) or "fresh pods", time.monotonic() - started)
        self.verify_healthy(log, phase="verify_fresh")

    @staticmethod
    def _shape(obj: dict) -> dict:
        spec = obj.get("spec") or {}
        if obj.get("kind") == "Service":
            return {"selector": spec.get("selector"), "targetPorts": [p.get("targetPort", p.get("port")) for p in spec.get("ports", []) or []]}
        containers = (spec.get("template") or {}).get("spec", {}).get("containers") or [{}]
        c = containers[0]
        return {"replicas": spec.get("replicas", 1), "env": {e.get("name"): e.get("value") or "" for e in c.get("env", []) or []},   # the API drops empty values
                "cpu_limit": ((c.get("resources") or {}).get("limits") or {}).get("cpu"),
                "cpu_request": ((c.get("resources") or {}).get("requests") or {}).get("cpu"),
                # fourth bank: containers beyond the service's own (the log-shipper sidecar of a release batch)
                "extra_containers": [x.get("name") for x in containers[1:]]}

    def _baseline(self) -> dict:
        if not hasattr(self, "_baseline_cache"):
            docs = [d for d in yaml.safe_load_all((REPO / "boutique" / "kubernetes-manifests-v0.10.3.yaml").read_text(encoding="utf-8")) if d]
            self._baseline_cache = {(d["kind"], d["metadata"]["name"]): self._shape(d) for d in docs
                                    if d["kind"] in ("Service", "Deployment") and d["metadata"]["name"] != "frontend-external"}
        return self._baseline_cache

    def health_problems(self) -> list[str]:
        problems = []
        data = self._json(["-n", self.ns, "get", "deployments,pods"])
        if data is None:
            return ["cannot read namespace boutique with admin credentials"]
        ready = {}
        for item in data.get("items", []):
            kind, name = item.get("kind"), item["metadata"]["name"]
            if kind == "Deployment":
                ready[name] = item.get("status", {}).get("readyReplicas", 0) or 0
            elif kind == "Pod":
                if item["metadata"].get("deletionTimestamp"):
                    problems.append(f"pod {name} terminating")
                    continue
                for cs in item.get("status", {}).get("containerStatuses", []) or []:
                    if not cs.get("ready"):
                        problems.append(f"pod {name} not ready")
                    if "waiting" in (cs.get("state") or {}):
                        problems.append(f"pod {name} waiting {cs['state']['waiting'].get('reason')}")
        for name in BOUTIQUE_DEPLOYMENTS:
            if ready.get(name, 0) < 1:
                problems.append(f"Deployment/{name} ready {ready.get(name, 0)}/1")
        # every Service and Deployment must be back at the release manifest's values (selector, targetPort,
        # replicas, environment, CPU limit): this is what the scenarios and their harmless side changes touch
        live = {(i["kind"], i["metadata"]["name"]): i for i in (self._json(["-n", self.ns, "get", "services,deployments"]) or {}).get("items", [])}
        for (kind, name), want in self._baseline().items():
            got = self._shape(live.get((kind, name)) or {"kind": kind})
            for key, value in want.items():
                if got.get(key) != value:
                    problems.append(f"{kind}/{name} {key} differs from the manifest: {got.get(key)!r}")
        injector = resource_present(self._run, "pod", "net-injector", namespace="infra-tools")
        if injector is None:
            problems.append("cannot confirm absence of pod infra-tools/net-injector")
        elif injector:
            problems.append("pod infra-tools/net-injector still exists (network delay may still be applied)")
        if not problems:
            ok, detail = self._check({"type": "http_probe", "path": "/", "contains": "Online Boutique"})
            if not ok:
                problems.append(f"home page not served: {detail}")
        return problems


def make_lifecycle(scenario: dict, admin_runner, lab_namespace: str, lab_k8s_dir: str) -> Lifecycle:
    """The lifecycle for the app a scenario belongs to (`app: boutique`, default = the lab app)."""
    if scenario.get("app") == "boutique":
        return BoutiqueLifecycle(admin_runner, lab_k8s_dir)
    return Lifecycle(admin_runner, lab_namespace, lab_k8s_dir)
