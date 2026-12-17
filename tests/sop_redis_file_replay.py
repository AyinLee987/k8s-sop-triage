"""Probe-based runtime attributions with missing, unbound, or changed Redis files."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, REDIS_CONF, FakeCluster
from sop_redis_event_replay import tools_for

from triage.agents import RuleBaselineAgent

FILES = (
    "missing",
    "no_key",
    "empty",
    "clipped",
    "masked_tail",
    "other_include",
    "extra",
    "duplicate",
    "reversed",
    "before",
    "acl",
    "separators",
)
WIRING = (
    "args",
    "mount",
    "source",
    "secret",
    "auth_mount",
    "probe_env",
    "duplicate_mount",
    "missing_auth",
    "key",
)
GOOD = ("plain", "crlf", "space", "additional")
GROUPS = {"files": FILES, "wiring": WIRING, "controls": GOOD, "override": ("after",)}


def fixture(case, api):
    cluster = FakeCluster("redis_runtime_auth")
    if api:
        cluster._clients_lose_redis()
    cm = cluster.configmaps["redis-config"]
    lines = REDIS_CONF.splitlines()
    spec = cluster.sts["spec"]["template"]["spec"]
    container = spec["containers"][0]
    config, auth = spec["volumes"]
    mounts = container["volumeMounts"]
    assert mounts[1]["name"] == "config" and config["name"] == "config"
    marker = "requirepass fake-only\n"
    texts = {
        "empty": "",
        "clipped": REDIS_CONF + " " * 2400 + "\n",
        "masked_tail": REDIS_CONF + " " * 2400 + "\n" + marker,
        "other_include": REDIS_CONF.replace("/etc/redis-auth/redis-auth.conf", "/other.conf"),
        "extra": REDIS_CONF + "timeout 50\n",
        "duplicate": REDIS_CONF + lines[-1] + "\n",
        "reversed": "\n".join(reversed(lines)),
        "before": marker + REDIS_CONF,
        "acl": REDIS_CONF + "aclfile fake-only\n",
        "separators": REDIS_CONF.replace("\n", "\u2028"),
        "crlf": REDIS_CONF.replace("\n", "\r\n"),
        "space": "\n\t" + "\n\n ".join(lines) + " \n",
        "after": REDIS_CONF + marker,
    }
    if case in texts:
        cm["redis.conf"] = texts[case]
    elif case == "missing":
        del cluster.configmaps["redis-config"]
    elif case == "no_key":
        cm.clear()
    elif case == "additional":
        cm["other"] = "x" * 2400
    elif case == "args":
        container["args"][-1] = "/other.conf"
    elif case == "mount":
        mounts[1]["mountPath"] = "/other"
    elif case == "source":
        config["configMap"]["name"] = "other"
    elif case == "secret":
        auth["secret"]["secretName"] = "other"
    elif case == "auth_mount":
        mounts[2]["mountPath"] = "/other"
    elif case == "probe_env":
        container["env"] = []
    elif case == "duplicate_mount":
        mounts.append(dict(mounts[1]))
    elif case == "missing_auth":
        spec["volumes"].remove(auth)
    elif case == "key":
        auth["secret"]["items"][0]["key"] = "other"
    elif case != "plain":
        raise ValueError("unknown experiment")
    return cluster


def run(case, api):
    tools = tools_for(fixture(case, api))
    d = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert "fake-only" not in repr((d, tools._cache))
    evidence = "\n".join(d.evidence)
    return {
        "cases": 1,
        "claims": int(d.status == "root_cause_found"),
        "runtime": int("运行时" in d.cause),
        "file": int("requirepass" in evidence),
        "same": int("基线一致" in evidence),
        "server_greeting": int("Ready to accept connections" in evidence),
        "unknown": int(d.status == "undetermined" and bool(d.unknowns)),
        "tools": tools.budget.tool_calls,
        "reads": len(tools.runner.calls),
    }


def collect():
    out = {}
    for group, cases in GROUPS.items():
        stats = Counter()
        for case in cases:
            for api in (False, True):
                stats.update(run(case, api))
        out[group] = stats
    return out


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
