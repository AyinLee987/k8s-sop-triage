"""Check complete, consistent EndpointSlice replies before counting ready entries."""

from __future__ import annotations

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
