"""Cut anonymous evidence from a temporary local copy of one learning incident.

Caller owns the namespace. Store controls separately from the replay corpus.
No kubectl, model, cluster write or secret lookup is exposed by this module.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from experiments.business import incident_copy as plan
from scripts import harness_session as h
from scripts import incident_metrics as measures
from scripts import incident_projection as resources
from triage.log_time import NS, timestamp_ns

KINDS = (
    "pods",
    "deployments",
    "replicasets",
    "services",
    "endpointslices",
    "endpoints",
    "events",
)
FIELDS = {
    "http.req.id",
    "http.req.method",
    "http.req.path",
    "http.resp.bytes",
    "http.resp.status",
    "http.resp.took_ms",
    "session",
    "message",
    "severity",
    "timestamp",
    "time",
    "currency",
    "curr.new",
    "curr.old",
    "product",
    "quantity",
    "id",
    "name",
    "hostname",
    "pid",
    "logger",
    "status",
    "took_ms",
    "cycle",
    "attempt",
    "waited_ms",
    "target",
    "path",
    "error",
    "bytes",
    "interval_s",
}
IDS = re.compile(r"(?i)\b[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}\b")
EMAIL = re.compile(r"[a-zA-Z0-9.+_%-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PRIVATE = re.compile(
    r"(?i)(?:\b(?:password|bearer|credential|authorization|api_key|token|credit_card_number|cvv)\b|[0-9]{13,19}(?!\d))"
)


def require(ok):
    if not ok:
        raise ValueError("invalid incident snapshot")


class Aliases:
    """One mapping for the pod set, destroyed after the run."""

    def __init__(self):
        self.ids = {}

    def alias(self, key):
        return self.ids.setdefault(key, f"ref-{len(self.ids) + 1:07}")

    def text(self, s):
        if "PaymentService#Charge invoked" in s:
            return "PaymentService#Charge invoked [payment data removed]"
        if "Transaction processed:" in s:
            return "Transaction processed: [payment data removed]"
        if PRIVATE.search(s) or len(s) > 4096:
            return "[content omitted]"
        return EMAIL.sub("[email removed]", IDS.sub(lambda m: self.alias(m.group()), s))

    def body(self, line):
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if not isinstance(row, dict):
            return self.text(line)
        out = {}
        for k, v in row.items():
            if k not in FIELDS:
                continue
            if type(v) in (int, float, bool):
                out[k] = v
            elif isinstance(v, str):
                if k in ("session", "http.req.id") and v:
                    out[k] = self.alias(v)
                else:
                    out[k] = self.text(v)
        return h.encode(out)


def bounded(text, low, high):
    for line in text.splitlines():
        at, sep, body = line.partition(" ")
        t = timestamp_ns(at)
        require(sep and t is not None)
        if low <= t < high:
            yield at, body


def stamp(t):
    return datetime.fromtimestamp(t, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _env(item, kind):
    obj = item["spec"]
    if kind != "pods":
        obj = obj["template"]["spec"]
    (server,) = [c for c in obj["containers"] if c["name"] == "server"]
    return {
        x["name"]: x["value"]
        for x in server["env"]
        if x["name"].endswith("_ADDR") or x["name"] == "RELEASE_TAG"
    }


def bindings(kind, rows):
    if kind in ("deployments", "pods", "replicasets"):
        return {
            r["metadata"]["name"]: _env(r, kind)
            for r in rows
            if r["metadata"]["name"].split("-")[0] == "checkoutservice"
        }
    if kind == "services":
        return {
            r["metadata"]["name"]: sorted(p["port"] for p in r["spec"]["ports"])
            for r in rows
        }
    return {}


def projected_resources(ns, call, cutoff):
    result = {}
    for kind in KINDS:
        obj = json.loads(call("get", kind, "-n", ns, "-o", "json"))
        items = obj["items"]
        view = resources.project(kind, items, ns, cutoff)
        require(bindings(kind, items) == bindings(kind, view))
        names = [row["metadata"]["name"] for row in view]
        require(len(names) == len(set(names)))
        result[kind] = view
    return result


def frozen_resources(ns, call, cutoff):
    result = projected_resources(ns, call, cutoff)
    validate_endpoints(ns, result)
    return result


def validate_endpoints(ns, view):
    svc = bindings("services", view["services"])
    for endpoint in (plan.TARGET, plan.GOOD, plan.catalogue(ns)):
        host, port = endpoint.split(":")
        require(int(port) in svc.get(host.split(".")[0], ()))
    for kind in ("pods", "deployments"):
        (current,) = bindings(kind, view[kind]).values()
        require(
            current[plan.KEY] == plan.TARGET
            and current["PRODUCT_CATALOG_SERVICE_ADDR"] == plan.catalogue(ns)
            and current["RELEASE_TAG"] == plan.RELEASE
        )
    history = bindings("replicasets", view["replicasets"])
    require({row[plan.KEY] for row in history.values()} == {plan.GOOD, plan.TARGET})


def verify_pods(current, view):
    def ids(rows):
        result = set()
        for p in rows:
            running = []
            for c in p["status"]["containerStatuses"]:
                require(c["ready"] is True)
                running.append(
                    (c["name"], c["restartCount"], c["state"]["running"]["startedAt"])
                )
            require(running and len(running) == len(p["spec"]["containers"]))
            result.add(
                (p["metadata"]["name"], p["metadata"]["uid"], tuple(sorted(running)))
            )
        return result

    require(
        len(view["pods"]) == len(current) == 15
        and ids(current.values()) == ids(view["pods"])
    )


def route(view, name):
    """Verify a single ready TCP endpoint without extrapolating to a particular RPC."""
    (service,) = [r for r in view["services"] if r["metadata"]["name"] == name]
    (port,) = service["spec"]["ports"]
    (sl,) = [
        r
        for r in view["endpointslices"]
        if r["metadata"]["labels"]["kubernetes.io/service-name"] == name
    ]
    (ep,) = sl["endpoints"]
    (target,) = sl["ports"]
    ref = ep["targetRef"]
    (pod,) = [r for r in view["pods"] if r["metadata"]["uid"] == ref["uid"]]
    match = ep["conditions"]
    require(
        port["targetPort"] == target["port"]
        and port["protocol"] == target["protocol"] == "TCP"
    )
    require(
        match["ready"] is True and not match.get("terminating") and ref["kind"] == "Pod"
    )
    require(
        ref["name"] == pod["metadata"]["name"]
        and ref["namespace"]
        == pod["metadata"]["namespace"]
        == service["metadata"]["namespace"]
    )
    require(
        pod["metadata"]["labels"]["app"] == service["spec"]["selector"]["app"] == name
    )
    require(ep["addresses"] == [pod["status"]["podIP"]])
    return port["port"], target["port"]


def timed_logs(current, logs, cut):
    lower = cut - 1000
    aliases = Aliases()
    pages = {}
    for app, pod in sorted(current.items()):
        name = pod["metadata"]["name"]
        for c in pod["spec"]["containers"]:
            raw = logs(name, c["name"], stamp(lower), True)
            page = [
                at + " " + aliases.body(line)
                for at, line in bounded(raw, lower * NS, cut * NS)
            ]
            require(app != "frontend" or page)
            text = "\n".join(page)
            require(not IDS.search(text) and not EMAIL.search(text))
            pages[name + " " + c["name"]] = text
    require(len(pages) == 16)
    return pages


def _window(page, cut, seconds):
    return "\n".join(body for _, body in bounded(page, (cut - seconds) * NS, cut * NS))


def validity(text):
    complete = {}
    errors = {}
    seen = {}
    products = 0
    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        row = json.loads(line)
        if (
            row.get("http.req.path", "").startswith("/product/")
            and row.get("http.resp.status") == 200
            and row.get("message") == "request complete"
        ):
            products += 1
        if (
            row.get("http.req.path") != "/cart/checkout"
            or row.get("http.req.method") != "POST"
        ):
            continue
        key = row["http.req.id"]
        session = row.get("session")
        require(isinstance(key, str) and key and isinstance(session, str) and session)
        require(seen.setdefault(key, session) == session)
        if row.get("message") == "request complete":
            require(key not in complete)
            complete[key] = row["http.resp.status"]
        if row.get("message") == "request error":
            require(key not in errors)
            errors[key] = str(row.get("error", ""))
    status = Counter(complete.values())
    return {
        "orders": len(complete),
        "success": status[200],
        "failed": status[500],
        "products": products,
        "failed_order_message": sum(
            "failed to complete the order" in errors.get(k, "") for k in complete
        ),
        "charge_error": sum(
            "failed to charge card" in errors.get(k, "") for k in complete
        ),
        "method_unknown": sum(
            v == 500
            and all(
                s in errors.get(k, "")
                for s in (
                    "failed to complete the order",
                    "failed to charge card",
                    "Unimplemented",
                    "Method not found",
                )
            )
            for k, v in complete.items()
        ),
    }


def window_measurement(front, since, cut):
    # Completion timestamps from the container bound this read, not the embedded application clock.
    return _window(front, cut, cut - since)


def sample_window(ns, current, call, logs):
    """Read the same 150-second frontend window and parallel CPU pair for both incidents."""
    plan.labels(ns)
    require(
        len(current) == 15
        and all(p["metadata"]["namespace"] == ns for p in current.values())
    )
    front = current["frontend"]["metadata"]["name"]
    # Original run took the frontend observation and a 22s CPU pair concurrently.
    with ThreadPoolExecutor(max_workers=2) as pool:
        task = pool.submit(measures.metrics, ns, call)
        moment = int(time.time()) - 1
        seconds = 150
        first = logs(front, "server", stamp(moment - seconds), True)
        initial = window_measurement(first, moment - seconds, moment)
        metrics = task.result()
    return front, moment, seconds, initial, metrics


def capture(ns, current, call, logs, symptom, out):
    """Run once after the confirmation delay. Never persist a raw credential or customer field."""
    front, moment, seconds, initial, metrics = sample_window(ns, current, call, logs)
    observed = validity(initial)
    summary = measures.observation(initial, seconds)
    require(
        summary["checkout_attempts"] == observed["orders"]
        and summary["checkout_failed"] == summary["checkout_5xx"] == observed["failed"]
        and summary["card_rejected"] == 0
    )
    cut = int(time.time()) - 1
    snapshot = frozen_resources(ns, call, stamp(cut))
    verify_pods(current, snapshot)
    for target in ("emailservice", "paymentservice", "productcatalogservice"):
        route(snapshot, target)
    pages = timed_logs(current, logs, cut)
    same = window_measurement(pages[front + " server"], moment - seconds, moment)
    require(observed == validity(same))
    # Combine only the complaint, the observation summary and the measured table.
    ticket = measures.ticket(ns, symptom, initial, seconds, metrics)
    require(
        all(
            k not in ticket
            for k in ("FL05", "Unimplemented", "Method not found", plan.TARGET)
        )
    )
    evidence, control = package(
        ns, snapshot, pages, cut, ticket, observed, summary, moment, seconds
    )
    controls_only = Path(out) / "host.json"
    h.put(controls_only, control)
    require(
        observed["orders"] == observed["failed"] == observed["method_unknown"] > 0
        and observed["products"] > 0
    )
    h.put(Path(out) / "corpus.json", evidence)
    return control


def package(ns, snapshot, pages, cut, ticket, observed, summary, moment, seconds):
    require(not EMAIL.search(ticket) and not IDS.search(ticket))
    evidence = {
        "namespace": ns,
        "resources": snapshot,
        "logs": pages,
        "cut": stamp(cut),
        "start": stamp(cut - 1000),
        "ticket": ticket,
    }
    require(len(h.encode(evidence).encode()) <= 32 * 1024 * 1024)
    control = {
        "observed": observed,
        "summary": {
            k: summary[k]
            for k in (
                "requests",
                "http_500",
                "checkout_attempts",
                "checkout_failed",
                "checkout_5xx",
                "card_rejected",
            )
        },
        "cut": stamp(cut),
        "observed_end": stamp(moment),
        "seconds": seconds,
        "pages": len(pages),
        "counts": {kind: len(rows) for kind, rows in snapshot.items()},
        "log_lines": sum(len(x.splitlines()) for x in pages.values()),
        "fingerprint": h.digest(evidence),
    }
    return evidence, control
