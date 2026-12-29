"""Freeze the slow-page learning incident, with no cluster or control access of its own."""

from __future__ import annotations

import re
import time
from pathlib import Path

from scripts import harness_session as h
from scripts import incident_freeze as freeze
from scripts import incident_metrics as measures
from scripts.incident_freeze import require
from triage import boutique, remediate

RELEASE = "2026.11.25-4"
CATALOGUE = "productcatalogservice:3550"
CHECKOUT = {
    "PRODUCT_CATALOG_SERVICE_ADDR": CATALOGUE,
    "PAYMENT_SERVICE_ADDR": "paymentservice:50051",
    "SHIPPING_SERVICE_ADDR": "shippingservice:50051",
    "EMAIL_SERVICE_ADDR": "emailservice:5000",
    "CURRENCY_SERVICE_ADDR": "currencyservice:7000",
    "CART_SERVICE_ADDR": "cartservice:7070",
}
# (request, limit) in millicores, before and after the release.
CPU = {
    "frontend": ((100, 200), (25, 25)),
    "checkoutservice": ((100, 200), (120, 120)),
    "recommendationservice": ((100, 200), (100, 200)),
    "cartservice": ((200, 300), (200, 300)),
}


def _cpu(container):
    return tuple(
        measures.pm.cpu_m(container["resources"][k]["cpu"])
        for k in ("requests", "limits")
    )


def _check_version(row, kind, app, released):
    spec = row["spec"] if kind == "pods" else row["spec"]["template"]["spec"]
    entries = spec["containers"]
    containers = {c["name"]: c for c in entries}
    require(len(containers) == len(entries))
    side = released and app == "cartservice"
    require(set(containers) == ({"server", "log-shipper"} if side else {"server"}))
    if side:
        require(_cpu(containers["log-shipper"]) == (20, 20))
    require(_cpu(containers["server"]) == CPU[app][released])
    env = freeze._env(row, kind)
    require(env.pop("RELEASE_TAG", None) == (RELEASE if released else None))
    if app == "checkoutservice":
        require(env == CHECKOUT)
    if app in ("recommendationservice", "frontend"):
        require(env["PRODUCT_CATALOG_SERVICE_ADDR"] == CATALOGUE)


def verify_release(view):
    """Require the original and serving versions, not just two CPU numbers anywhere."""
    for pod in view["pods"]:
        require(pod["spec"]["nodeName"] == measures.NODE)
    for app in CPU:
        for kind in ("pods", "deployments", "replicasets"):
            rows = [r for r in view[kind] if r["metadata"]["labels"]["app"] == app]
            if kind == "replicasets":
                require(sorted(r["spec"]["replicas"] for r in rows) == [0, 1])
            else:
                require(len(rows) == 1)
            for row in rows:
                released = kind != "replicasets" or row["spec"]["replicas"] == 1
                _check_version(row, kind, app, released)

    require(freeze.route(view, "productcatalogservice") == (3550, 3550))
    require(freeze.route(view, "frontend") == (80, 8080))
    require(freeze.route(view, "checkoutservice") == (5050, 5050))
    for address in CHECKOUT.values():
        name, port = address.split(":")
        require(int(port) in freeze.bindings("services", view["services"])[name])


def throttle(table, front):
    """Use the exact window fraction, even if rounded to 0%. Never use lifetime CFS."""
    (row,) = [s for s in table.splitlines() if s.startswith(f"| {front} |")]
    cells = [v.strip() for v in row.split("|")]
    require(cells[4] == "25")
    if cells[5] == "-":
        return None, None
    match = re.fullmatch(r"\d+%（(\d+)/(\d+)）", cells[5])
    require(match)
    hit, total = map(int, match.groups())
    require(0 <= hit <= total and total > 0)
    return hit, total


def capture_slow(ns, current, call, logs, symptom, out):
    """After the settle delay, write host controls, then release evidence only on success."""
    require(set(current) == boutique.SERVICES)
    front, moment, seconds, initial, metrics = freeze.sample_window(
        ns, current, call, logs
    )
    summary = measures.observation(initial, seconds)
    # Apply the original user filter before anonymizing the monitor and crawler sessions.
    rows = remediate._window(initial)[0]
    require(len(rows) == summary["requests"])
    hit, total = throttle(metrics, front)
    observed = {
        "products": sum(
            r.method == "GET" and r.path.startswith("/product/") and r.status == 200
            for r in rows
        ),
        "slow_180ms": summary["slow_180ms"],
        "http_5xx": summary["http_500"],
        "frontend_throttled_periods": hit,
        "frontend_periods": total,
    }
    cut = int(time.time()) - 1
    view = freeze.projected_resources(ns, call, freeze.stamp(cut))
    freeze.verify_pods(current, view)
    verify_release(view)

    def checked_logs(pod, container, since, timestamps):
        raw = logs(pod, container, since, timestamps)
        if (pod, container) == (front, "server"):
            require(freeze.window_measurement(raw, moment - seconds, moment) == initial)
        return raw

    pages = freeze.timed_logs(current, checked_logs, cut)
    ticket = measures.ticket(ns, symptom, initial, seconds, metrics)
    require(RELEASE not in ticket)
    evidence, control = freeze.package(
        ns, view, pages, cut, ticket, observed, summary, moment, seconds
    )
    encoded = h.encode(evidence)
    h.safe(encoded)
    require(not re.search(r"(?i)\bF[TLV]\d\d\b|\bnetem\b|\bground_truth\b", encoded))
    h.put(Path(out) / "host.json", control)
    require(
        observed["products"] > 0
        and observed["slow_180ms"] > 0
        and observed["http_5xx"] == 0
        and hit is not None
        and hit > 0
    )
    h.put(Path(out) / "corpus.json", evidence)
    return control
