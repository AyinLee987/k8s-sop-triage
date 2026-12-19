"""Check complete, consistent EndpointSlice replies before counting ready entries."""

from __future__ import annotations

import re
from ipaddress import ip_address

LABEL = "kubernetes.io/service-name"
API = "discovery.k8s.io/v1"


def complete_list(data, namespace):
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return False
    meta = data.get("metadata", {})
    if not isinstance(meta, dict):
        return False
    remaining = meta.get("remainingItemCount", 0)
    return (
        meta.get("namespace", namespace) == namespace
        and meta.get("continue", "") == ""
        and type(remaining) is int
        and remaining == 0
        and "deletionTimestamp" not in meta
    )


def _belongs(item, namespace, service, service_uid, typed):
    if not isinstance(item, dict) or not isinstance(item.get("endpoints"), list):
        return False
    if item.get("kind", "EndpointSlice") != "EndpointSlice" or item.get("apiVersion", API) != API:
        return False
    # The old in-memory fixtures supply bare endpoint arrays. A real typed
    # slice must identify the namespace and the selected Service.
    meta = item.get("metadata", {})
    if not isinstance(meta, dict) or "deletionTimestamp" in meta:
        return False
    labels = meta.get("labels", {})
    if not isinstance(labels, dict):
        return False
    require_identity = (
        typed or service_uid is not None or any(k in item for k in ("kind", "apiVersion", "metadata"))
    )
    if require_identity and (meta.get("namespace") != namespace or labels.get(LABEL) != service):
        return False
    owners = meta.get("ownerReferences", [])
    if not isinstance(owners, list):
        return False
    for owner in owners:
        if not isinstance(owner, dict):
            return False
        if owner.get("kind") == "Service":
            if owner.get("apiVersion", "v1") != "v1" or owner.get("name") != service:
                return False
            if service_uid is not None and owner.get("uid") != service_uid:
                return False
    return True


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def ready_entries(data, namespace, service, *, service_uid=None):
    """Return ready identifiers or None for a gap. A count-only entry has no identifier."""
    if not complete_list(data, namespace):
        return None
    kind = data.get("kind", "List")
    version = "v1" if kind == "List" else API
    if kind not in ("List", "EndpointSliceList") or data.get("apiVersion", version) != version:
        return None
    typed = "kind" in data or "apiVersion" in data
    entries = []
    for item in data["items"]:
        if not _belongs(item, namespace, service, service_uid, typed):
            return None
        for endpoint in item["endpoints"]:
            cond = endpoint.get("conditions") if isinstance(endpoint, dict) else None
            if not isinstance(cond, dict) or type(cond.get("ready")) is not bool:
                return None
            target = endpoint.get("targetRef", {})
            if (
                not isinstance(target, dict)
                or target.get("namespace", namespace) != namespace
                or ("targetRef" in endpoint and not _text(target.get("name")))
            ):
                return None
            addresses = endpoint.get("addresses", [])
            if "addresses" in endpoint and (
                not isinstance(addresses, list) or not addresses or not all(_text(a) for a in addresses)
            ):
                return None
            if cond["ready"]:
                entries.append(target.get("name") or ",".join(addresses))
    return entries


POD_UID_COUNT = "ready_endpoint_distinct_pod_uid_count"
# Pod and EndpointSlice names use IsDNS1123Subdomain, bounded as a whole.
_DNS_PART = re.compile(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?")
_UID = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,126}[A-Za-z0-9])?")


def _identity(row):
    name, uid = row["name"], row["uid"]
    if not (
        _UID.fullmatch(uid) and len(name) <= 253 and all(_DNS_PART.fullmatch(p) for p in name.split("."))
    ):
        raise ValueError("missing or ambiguous object identity")
    return name, uid


def _pod_references(service, data, namespace):
    """After ready_entries validation, require a single, owned set of Pod references.

    Only Kubernetes object references within this read are counted. Even a
    well-formed UID does not establish live Pod health or delivery of traffic.
    """
    meta = service["metadata"]
    name, service_uid = _identity(meta)
    if (
        service["kind"] != "Service"
        or service["apiVersion"] != "v1"
        or meta["namespace"] != namespace
        or "deletionTimestamp" in meta
        or service["spec"].get("publishNotReadyAddresses", False) is not False
        or not data["items"]
        or data["kind"] not in ("List", "EndpointSliceList")
        or data["apiVersion"] != ("v1" if data["kind"] == "List" else API)
    ):
        return None

    slices = set()
    reserved = {service_uid}
    by_name, by_uid = {}, {}
    for item in data["items"]:
        # A generic kubectl List does not by itself specify item types.
        if data["kind"] == "List" and (item["kind"] != "EndpointSlice" or item["apiVersion"] != API):
            return None
        metadata = item["metadata"]
        key, uid = _identity(metadata)
        if key in slices or uid in reserved or uid in by_uid:
            return None
        slices.add(key)
        reserved.add(uid)
        (owner,) = metadata["ownerReferences"]
        if (
            owner["kind"] != "Service"
            or owner["apiVersion"] != "v1"
            or owner["controller"] is not True
            or _identity(owner) != (name, service_uid)
        ):
            return None
        family = {"IPv4": 4, "IPv6": 6}[item["addressType"]]
        for member in item["endpoints"]:
            if not member["conditions"]["ready"]:
                continue
            if not member["addresses"] or any(
                "%" in addr or ip_address(addr).version != family for addr in member["addresses"]
            ):
                return None
            ref = member["targetRef"]
            if ref["kind"] != "Pod" or ref.get("apiVersion", "v1") != "v1" or ref["namespace"] != namespace:
                return None
            pod, pod_uid = _identity(ref)
            if (
                pod_uid in reserved
                or by_name.setdefault(pod, pod_uid) != pod_uid
                or by_uid.setdefault(pod_uid, pod) != pod
            ):
                return None
    return len(by_uid)


def distinct_ready_pod_refs(service, data, namespace):
    """Optional corroboration. Do not discard a valid entry count when identities are missing."""
    try:
        meta = service["metadata"]
        if ready_entries(data, namespace, meta["name"], service_uid=meta["uid"]) is None:
            return None
        return _pod_references(service, data, namespace)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None
