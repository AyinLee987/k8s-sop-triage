"""Project one kubelet counter page and one core/v1 Event list independently."""

from scripts.liveness_projection import OUTCOMES, RESULT, parse

READINESS = "Readiness probe failed:"
HEALTH = READINESS + " timeout: health rpc did not complete within 1s"
CONNECT = READINESS + " timeout: failed to connect service "


def _identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing identity")
    return value


def counters(page, namespace, pod, uid):
    """Keep absent failure/unknown series distinct from measured zeroes."""
    target = {
        "namespace": _identifier(namespace),
        "pod": _identifier(pod),
        "probe_type": "Readiness",
        "container": "server",
    }
    _identifier(uid)
    out = {}
    for line in page.splitlines():
        if line.split("{", 1)[0] != RESULT:
            continue
        _, labels, value = parse(line)
        if any(labels[k] != v for k, v in target.items()):
            continue
        if labels.pop("pod_uid", None) != uid:
            raise ValueError("unbound readiness counter")
        field = OUTCOMES.get(labels.pop("result", None))
        if not field or labels != target or field in out:
            raise ValueError("duplicate or unsupported readiness series")
        if value >= 2**53 or value != int(value):
            raise ValueError("invalid readiness counter")
        out[field] = int(value)
    if "success" not in out:
        raise ValueError("missing readiness success counter")
    return {"failed": None, "unknown": None, **out}


def _mapping(value):
    if not isinstance(value, dict) or not value:
        raise ValueError("invalid event record")
    return value


def _count(event):
    # A series reports the aggregate, not additional occurrences to add to count.
    series = event.get("series")
    count = (event if series is None else _mapping(series)).get("count")
    if type(count) is not int or count < 1:
        raise ValueError("missing or invalid event count")
    return count


def events(items, namespace, pod, uid):
    """Count attributed event occurrences, not distinct probes or counter deltas."""
    target = (_identifier(namespace), _identifier(pod), _identifier(uid))
    seen = set()
    out = {"health": 0, "connect": 0, "other": 0}
    for event in items:
        _mapping(event)
        if event.get("reason") != "Unhealthy" or event.get("type") != "Warning":
            continue
        obj = _mapping(event.get("involvedObject"))
        if _identifier(obj.get("kind")) != "Pod":
            continue
        identity = tuple(_identifier(obj.get(k)) for k in ("namespace", "name", "uid"))
        if identity[:2] != target[:2] and identity[2] != uid:
            continue
        if identity != target:
            raise ValueError("conflicting Pod identity")
        message = _identifier(event.get("message"))
        if not message.startswith(READINESS):
            continue
        if _identifier(obj.get("fieldPath")) != "spec.containers{server}":
            continue
        if _identifier(_mapping(event.get("source")).get("component")) != "kubelet":
            continue
        metadata = _mapping(event.get("metadata"))
        if (
            event.get("kind", "Event") != "Event"
            or event.get("apiVersion", "v1") != "v1"
            or metadata.get("namespace", namespace) != namespace
        ):
            raise ValueError("unexpected event identity")
        event_uid = _identifier(metadata.get("uid"))
        if event_uid in seen:
            raise ValueError("duplicate event UID")
        seen.add(event_uid)
        if message == HEALTH or message.startswith(HEALTH + ": "):
            key = "health"
        elif message.startswith(CONNECT) and message[len(CONNECT) :].strip():
            key = "connect"
        else:
            key = "other"
        out[key] += _count(event)
    return out
