"""Verify one source container restart without rewriting the preflight baseline."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from itertools import groupby

from scripts import log_retry_receipts as audit

h, need = audit.h, audit.need
SUMMARY = {
    "source_pods_ready": 15,
    "source_restarts": 1,
    "reason": "OOMKilled",
    "exit": 137,
    "probe_repeated": True,
}
END = {"recovered": 2, "source": SUMMARY, "temporary_nodes": 0}


def identity(pods):
    return sorted(
        (
            p["metadata"]["name"],
            p["metadata"]["uid"],
            tuple(
                (v["name"], v["containerID"], v["restartCount"])
                for v in p["status"]["containerStatuses"]
            ),
        )
        for p in pods
    )


def check(pods, before, *, window, expected=None, service="paymentservice"):
    need(service in {"paymentservice", "currencyservice"})
    need(
        len(pods) == 15
        and all(
            p["status"]["phase"] == "Running"
            and p["status"]["containerStatuses"]
            and all(v["ready"] for v in p["status"]["containerStatuses"])
            for p in pods
        )
    )
    current = h.digest(identity(pods))
    need(current != before and (expected is None or current == expected))
    prior = deepcopy(pods)
    (changed,) = [p for p in prior if p["metadata"]["labels"].get("app") == service]
    (status,) = changed["status"]["containerStatuses"]
    old = status["lastState"]["terminated"]
    need(old["reason"] == "OOMKilled" and old["exitCode"] == 137)
    need(
        window[0] <= datetime.fromisoformat(old["finishedAt"]).timestamp() <= window[1]
    )
    need(
        old["containerID"]
        and old["containerID"] != status["containerID"]
        and status["restartCount"] >= 1
    )
    status["containerID"] = old["containerID"]
    status["restartCount"] -= 1
    need(h.digest(identity(prior)) == before)
    return current


def failure(scene):
    entries = (scene / "status").read_text(encoding="utf8").splitlines()
    trail = [line.split(" ", 1)[1] for line in entries]
    stamps = [datetime.fromisoformat(line.split(" ", 1)[0]) for line in entries]
    need(trail[-1] == "failed" and not any(x.endswith("failed") for x in trail[:-1]))
    need(
        tuple(k for k, _ in groupby(x for x in trail if x in audit.PHASES))
        == audit.PHASES[:-1]
    )
    need(
        trail[-5:-1]
        == [
            "verify_recovered ok",
            "home_latency ok",
            "verify_healthy ok",
            "home_latency ok",
        ]
    )
    error = (scene / "fault.txt").read_text(encoding="utf8")
    need(
        "gate.healthy()" in error
        and error.strip().endswith("ValueError: original changed")
    )
    wait = (
        stamps[trail.index("collect")] - stamps[trail.index("confirmed, waiting 600s")]
    ).total_seconds()
    need(wait >= 600 and stamps == sorted(stamps))
    window = (
        stamps[trail.index("ready")].timestamp(),
        stamps[trail.index("restoring")].timestamp(),
    )
    return {
        "wait": wait,
        "collections": 1 + trail.count("retry collection"),
        "postcheck": "source_changed",
    }, window


def verify(lab, scene):
    timing, window = failure(scene)
    note = h.get(lab / "restart-check.json")
    need(note["event"] == SUMMARY and note["prior"] == h.get(lab / "before.json"))
    need(note["window"] == list(window) and note["when"] > window[1])
    pods = h.get(lab / "source-check.json")
    check(pods, note["prior"], window=window, expected=note["current"])
    return timing
