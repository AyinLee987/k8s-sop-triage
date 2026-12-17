"""Use dated API failures to challenge the 'new replicas only' premise of a rotation claim."""

from __future__ import annotations

import re
from dataclasses import dataclass

from triage import redis_events
from triage.agents import sop_steps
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
