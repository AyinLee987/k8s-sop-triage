"""Conditional CPU changes for the local Boutique calibration tool only."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass, field

from triage import boutique
from triage.holmes_io import parse_object

NS = "boutique"
_PAIR = ("limits", "requests")
_BAD = (KeyError, TypeError, ValueError, IndexError, AttributeError, RecursionError, OverflowError)


class SweepError(RuntimeError):
    """Safe to display. Never include arbitrary kubectl responses, templates, or environment data."""


def _check(ok, msg):
    if not ok:
        raise SweepError(msg)


def main_container(service):
    _check(service in boutique.BOUTIQUE_DEPLOYMENTS, "unsupported calibration service")
    return {"redis-cart": "redis", "loadgenerator": "main"}.get(service, "server")


def cpu(value):
    """Canonical Kubernetes CPU strings for positive cores, including exact millicore decimals."""
    _check(
        type(value) is str
        and re.fullmatch(r"(?:[0-9]{1,10}m|[0-9]{1,7}(?:\.[0-9]{1,3})?|\.[0-9]{1,3})", value),
        "expected positive CPU in cores or millicores",
    )
    if value.endswith("m"):
        amount = int(value[:-1])
    else:
        whole, _, fraction = value.partition(".")
        amount = int(whole or "0") * 1000 + int(fraction.ljust(3, "0"))
    _check(amount > 0, "zero CPU is not a calibration value")
    return f"{amount}m" if amount % 1000 else str(amount // 1000)


def _unique(items, name):
    _check(type(items) is list, "missing container list")
    names = [i["name"] for i in items]
    _check(len(set(names)) == len(names) and name in names, "missing or duplicate main container")
    return names.index(name)


def _values(container):
    return tuple(container["resources"][key]["cpu"] for key in _PAIR)


@dataclass(frozen=True)
class Snapshot:
    uid: str
    version: str
    generation: int
    index: int
    values: tuple[str, str]
    spec: dict = field(repr=False)
    status: dict = field(repr=False)


def _snapshot(response, service):
    _check(response.ok and not response.timed_out, "Deployment read or patch failed")
    try:
        data = parse_object(response.stdout)
        m = data["metadata"]
        spec = data["spec"]
        _check(
            data["kind"] == "Deployment"
            and data["apiVersion"] == "apps/v1"
            and m["namespace"] == NS
            and m["name"] == service
            and not m.get("deletionTimestamp")
            and all(type(m[k]) is str and m[k].strip() for k in ("uid", "resourceVersion"))
            and type(m["generation"]) is int
            and m["generation"] > 0
            and spec["selector"] == {"matchLabels": {"app": service}}
            and type(spec["replicas"]) is int
            and spec["replicas"] > 0
            and not spec.get("paused"),
            "unverified, paused or unavailable Deployment",
        )
        containers = spec["template"]["spec"]["containers"]
        index = _unique(containers, main_container(service))
        values = _values(containers[index])
        for v in values:
            cpu(v)
        return Snapshot(
            m["uid"], m["resourceVersion"], m["generation"], index, values, spec, data.get("status", {})
        )
    except _BAD:
        raise SweepError("invalid Deployment or missing CPU settings") from None


class _Incomplete(SweepError):
    """An observed but unavailable rollout, distinct from a transport or permission failure."""


def _incomplete(snapshot, service, result):
    status = snapshot.status
    if result.timed_out or result.code != 1 or not isinstance(status, dict):
        return False
    reason = result.stderr.strip()
    if reason not in (
        "error: timed out waiting for the condition",
        f'error: deployment "{service}" exceeded its progress deadline',
    ):
        return False
    observed = status.get("observedGeneration")
    total = status.get("replicas")
    updated = status.get("updatedReplicas")
    available = status.get("availableReplicas", 0)
    return (
        all(type(n) is int for n in (observed, total, updated, available))
        and observed == snapshot.generation
        and 0 < updated <= total
        and 0 <= available < total
    )


class Calibration:
    """One service per context. A confirmed change owns only this UID and expected spec."""

    def __init__(self, runner, service):
        self.runner = runner
        self.name = main_container(service)
        self.service = service
        self.target = "deployment/" + service
        self.original = self._read()
        self.current = self.original
        self.uncertain = False
        self.entered = False
        self.closed = False

    def _read(self):
        return _snapshot(self.runner.run(["-n", NS, "get", self.target, "-o", "json"], 20), self.service)

    def verify(self):
        # The rollout controller also updates annotations and may advance generation.
        # Compare the complete spec, then use the fresh version to guard the next write.
        fresh = self._read()
        _check(
            fresh.uid == self.current.uid and fresh.spec == self.current.spec,
            "Deployment was replaced or its specification changed",
        )
        return fresh

    def _change(self, values):
        self._write(self.verify(), values)

    def _write(self, before, values):
        if before.values == values:
            return
        prefix = f"/spec/template/spec/containers/{before.index}"
        paths = [prefix + "/resources/" + key + "/cpu" for key in _PAIR]
        conditions = [
            ("/metadata/uid", before.uid),
            ("/metadata/resourceVersion", before.version),
            ("/metadata/generation", before.generation),
            (prefix + "/name", self.name),
            *zip(paths, before.values, strict=True),
        ]
        ops = [{"op": "test", "path": path, "value": v} for path, v in conditions]
        ops.extend({"op": "replace", "path": path, "value": v} for path, v in zip(paths, values, strict=True))
        expected = deepcopy(before.spec)
        resources = expected["template"]["spec"]["containers"][before.index]["resources"]
        for key, value in zip(_PAIR, values, strict=True):
            resources[key]["cpu"] = value
        self.uncertain = True
        args = [
            "-n",
            NS,
            "patch",
            self.target,
            "--type=json",
            "-p",
            json.dumps(ops, separators=(",", ":")),
            "-o",
            "json",
        ]
        after = _snapshot(self.runner.run(args, 30), self.service)
        _check(
            after.uid == before.uid
            and after.spec == expected
            and after.version != before.version
            and after.generation > before.generation,
            "could not confirm the exact CPU change",
        )
        self.current = after
        self.uncertain = False

    def _restore(self):
        before = self._read()
        _check(before.uid == self.current.uid, "Deployment replaced before restore")
        if before.spec == self.original.spec:
            self.current = before
            self.uncertain = False
            self._wait()
            return
        _check(before.spec == self.current.spec, "configuration changed before restore")
        try:
            self._write(before, self.original.values)
        except (SweepError, OSError, UnicodeError):
            # Only a *restore* can be recovered this way. The desired original
            # spec was independently observed before we made any changes.
            fresh = self._read()
            if fresh.uid != before.uid or fresh.version == before.version:
                raise
            if fresh.spec == self.original.spec:
                self.current = fresh
                self.uncertain = False
            elif fresh.spec == before.spec:
                # A status update can race the patch's resourceVersion check.
                # Retry once, still testing the entire set of preconditions.
                self._write(fresh, self.original.values)
            else:
                raise
        self._wait()

    def _wait(self):
        rolled = self.runner.run(["-n", NS, "rollout", "status", self.target, "--timeout=150s"], 160)
        if not rolled.ok or rolled.timed_out:
            if _incomplete(self.verify(), self.service, rolled):
                raise _Incomplete("rollout incomplete")
            raise SweepError("rollout did not finish")
        self.verify()

    def apply(self, limit):
        _check(self.entered and not self.closed and not self.uncertain, "inactive or uncertain calibration")
        value = cpu(limit)
        self._change((value, value))
        self._wait()

    def try_level(self, limit):
        """Skip a known incomplete level only after fully restoring the original settings."""
        try:
            self.apply(limit)
        except _Incomplete:
            if self.current.values == self.original.values:
                raise
            self._cleanup()
            return False
        return True

    def __enter__(self):
        _check(not self.entered, "calibration already used")
        self.entered = True
        return self

    def __exit__(self, *_):
        if not self.closed:
            self.closed = True
            self._cleanup()

    def _cleanup(self):
        if not self.uncertain and self.current.values == self.original.values:
            return
        limit, request = self.original.values
        try:
            # An unacknowledged write could still be in flight. Never infer ownership
            # merely because its desired values appeared on a subsequent read.
            if self.uncertain:
                self.verify()
                _check(self.current.values != self.original.values, "unacknowledged write")
            self._restore()
        except (SweepError, KeyboardInterrupt, OSError, UnicodeError):
            self.closed = True
            raise SweepError(
                f"{self.service}/{self.name}: restore unconfirmed. Inspect before retry. "
                f"Original limit={limit} request={request}"
            ) from None
