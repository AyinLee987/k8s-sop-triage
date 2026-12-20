"""Use dated API failures to challenge the 'new replicas only' premise of a rotation claim."""

from __future__ import annotations

import re
from dataclasses import dataclass

from triage import redis_events, redis_source
from triage.agents import sop_steps
from triage.agents.base import AgentResult
from triage.budget import BudgetExceeded
from triage.log_time import NS, timestamp_ns
from triage.schema import Diagnosis

_WINDOW = 60 * NS
_NAME = re.compile(r"(api-[a-z0-9]+)-[a-z0-9]+")


@dataclass(frozen=True)
class Replica:
    name: str
    created: int
    started: int


def target(proposal, namespace):
    obj = proposal.object or {}
    return (
        proposal.status == "root_cause_found"
        and proposal.cause_category == "dependency_auth_failed"
        and bool(namespace)
        and obj.get("namespace", namespace) == namespace
        and obj.get("kind") == "Secret"
        and obj.get("name") == "redis-auth"
    )


def replicas(overview, namespace):
    if not namespace or sop_steps.overview_gap(overview, namespace):
        return {}
    deployments = [w for w in overview["workloads"] if (w.get("kind"), w.get("name")) == ("Deployment", "api")]
    if len(deployments) != 1:
        return {}
    seen = set()
    selected = {}
    for pod in overview["pods"]:
        name = pod.get("name")
        if not isinstance(name, str) or not (match := _NAME.fullmatch(name)):
            continue
        if name in seen:
            return {}
        seen.add(name)
        if "log_container" in pod:  # The peer comparison assumes a single unambiguous stream.
            continue
        if pod.get("owner") != "ReplicaSet/" + match[1] or not redis_events.current_container(pod, "api"):
            continue
        created = timestamp_ns(pod.get("created"))
        started = timestamp_ns(pod["containers"][0].get("running_since"))
        if created is not None and started is not None and created <= started:
            selected[name] = Replica(name, created, started)
    return selected


def failures(pod, lines):
    result = {}
    for line in lines:
        record = redis_events.auth_error(line, "redis_unavailable")
        if not record:
            continue
        raw = record.get("time")
        stamp = timestamp_ns(raw)
        if stamp is not None and stamp >= pod.started and not ({"timestamp", "ts"} & record.keys()):
            result[stamp] = raw
    return result


def earlier(old, new):
    return old.created < new.created and old.started < new.started


def compare(old, old_logs, new, new_logs):
    if not earlier(old, new):
        return None
    # Prefer the most recent corroborated pair, not the final two displayed log lines.
    for newer in sorted(new_logs, reverse=True):
        for older in sorted(old_logs, reverse=True):
            if older >= new.started and abs(newer - older) <= _WINDOW:
                return Diagnosis(
                    "undetermined",
                    "other",
                    "新旧 API 副本在相近时间均报认证失败，尚不能依据新副本单独失败推断 Secret 轮换",
                    evidence=[
                        f"Pod/{p.name} {t} redis_unavailable AuthenticationError"
                        for p, t in ((old, old_logs[older]), (new, new_logs[newer]))
                    ],
                    unknowns=["核对两个副本的实际密码来源、Redis 同期认证状态和变更时间。仍不能排除轮换。"],
                )
    return None


def from_samples(proposal, namespace, overview, app):
    if not app or not target(proposal, namespace):
        return None
    sample = app["logs"].get("Deployment/api") or {}
    names = sample.get("pods", [])
    if not names or len(names) > sop_steps.PODS_PER_WORKLOAD or len(set(names)) != len(names):
        return None
    pods = replicas(overview, namespace)
    raw = {n: [] for n in names if n in pods}
    for line in sample["lines"]:
        start, sep, text = line.partition("] ")
        if sep and start.startswith("[") and start[1:] in raw:
            raw[start[1:]].append(text)
    by_name = {n: failures(pods[n], lines) for n, lines in raw.items()}
    for new in sorted(by_name, key=lambda n: (-pods[n].started, n)):
        for old in sorted(by_name):
            if result := compare(pods[old], by_name[old], pods[new], by_name[new]):
                return result
    return None


def _candidate(evidence, overview, namespace):
    workload = evidence.get("workload", {})
    pod = evidence.get("pod", {})
    containers = workload.get("containers")
    if (
        workload.get("namespace") != namespace
        or workload.get("kind") != "Deployment"
        or workload.get("name") != "api"
        or "error" in workload
        or workload.get("truncated")
        or not isinstance(containers, list)
        or len(containers) != 1
        or containers[0].get("name") != "api"
        or evidence.get("branch") != "not_ready"
        or pod.get("ready") is not False
        or redis_source.SOURCE_FIELD in pod
    ):
        return None
    env = containers[0].get("env")
    if not isinstance(env, list) or not all(isinstance(x, str) for x in env):
        return None
    if [x for x in env if x.startswith("REDIS_PASSWORD")] != [
        "REDIS_PASSWORD <- secretKeyRef:redis-auth/password"
    ]:
        return None
    pods = replicas(overview, namespace)
    new = pods.get(pod.get("name"))
    if not new:
        return None
    lines = sop_steps._log_lines(evidence.get("logs"), new.name, False)
    logged = failures(new, lines or ())
    if not logged:
        return None
    ready = {p["name"] for p in overview["pods"] if p.get("ready") is True}
    eligible = [p for p in pods.values() if p.name in ready and earlier(p, new)]
    if not eligible:
        return None
    return new, logged, eligible


class ReceivedPeers:
    """Scoped to a single free investigation. Retain only validated failure times."""

    def __init__(self, namespace, plan):
        self.namespace = namespace
        self.new, self.logged, eligible = plan
        self.peers = {p.name: p for p in eligible}
        self.received: dict[str, dict[int, str] | None] = {}

    def observe(self, args, response):
        # Receive a real dispatched reply, never a tool intent or a trace label.
        # Only compare the current 60-line request in this investigation.
        if not isinstance(args, dict) or args.keys() - {"pod", "namespace", "previous", "tail"}:
            return
        name = args.get("pod")
        tail = args.get("tail", 60)
        if (
            type(name) is not str
            or name not in self.peers
            or args.get("namespace") not in (None, self.namespace)
            or args.get("previous", False) is not False
            or type(tail) is not int
            or tail != 60
        ):
            return
        lines = sop_steps._log_lines(response, name, False)
        if (not lines or len(lines) > 60 or "container" in response
                or response.get("namespace", self.namespace) != self.namespace):
            self.received[name] = None
            return
        times = failures(self.peers[name], lines)
        # A repeated identical request should return the cached page. Never
        # combine two changing or mismatched pages into a single observation.
        self.received[name] = times if self.received.get(name, times) == times else None

    def review(self, result, tools):
        if not target(result.diagnosis, self.namespace) or tools.namespace != self.namespace:
            return result
        ordered = sorted((self.peers[k] for k in self.received), key=lambda p: (-p.started, p.name))
        for old in ordered:
            times = self.received[old.name]
            held = compare(old, times, self.new, self.logged) if times else None
            tools.trace.add(
                type="sop_step",
                name="redis_peer_sample",
                phase="free",
                state="conflict" if held else "unavailable" if times is None else "no_pair",
                pod=old.name,
                cached=True,
                source="received",
            )
            if held:
                return AgentResult(held, result.stop_reason, [*result.notes, "redis_peer_review"])
        return result


def collect_peers(evidence, overview, namespace):
    plan = _candidate(evidence, overview, namespace)
    return ReceivedPeers(namespace, plan) if plan else None


def sample_one(result, tools, overview, evidence, *, observed=()):
    """Verify a specific submitted attribution with at most one current peer log read."""
    if not target(result.diagnosis, tools.namespace):
        return result
    plan = _candidate(evidence, overview, tools.namespace)
    if not plan:
        return result
    new, logged, eligible = plan
    # A completed observation has already been checked, even when the
    # requested page was unavailable. Only an unobserved peer can add evidence.
    eligible = [p for p in eligible if p.name not in observed]
    if not eligible:
        return result
    # Other same-argument requests still use the normal cache and duplicate cap.
    cached = {
        p.name
        for p in eligible
        if any(
            event.get("type") == "tool"
            and event.get("name") == "get_logs"
            and event.get("args")
            == {"pod": p.name, "namespace": tools.namespace, "previous": False, "tail": 60}
            for event in tools.trace.events
        )
    }
    old = min(eligible, key=lambda p: (p.name not in cached, -p.started, p.name))
    phase = "free" if "free_investigation" in result.notes else "branch"

    def note(state):
        tools.trace.add(
            type="sop_step",
            name="redis_peer_sample",
            phase=phase,
            state=state,
            pod=old.name,
            cached=old.name in cached,
        )

    if tools.budget.remaining() < 1:
        note("budget")
        return result
    try:
        response = tools.get_logs(old.name, previous=False, tail=60)
    except BudgetExceeded:
        # No new evidence was obtained. Do not erase the completed diagnosis.
        note("budget")
        return result
    lines = sop_steps._log_lines(response, old.name, False)
    if not lines:
        note("unavailable")
        return result
    held = compare(old, failures(old, lines), new, logged)
    if not held:
        note("no_pair")
        return result
    note("conflict")
    return AgentResult(held, result.stop_reason, [*result.notes, "redis_peer_review"])
