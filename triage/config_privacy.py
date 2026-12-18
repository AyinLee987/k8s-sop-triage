"""Minimize literal credential fields at the shared tool boundary.

These helpers retain setting names and reference types. They are not a general
secret scanner for arbitrary logs or application text.
"""

from __future__ import annotations

import re

HIDDEN = "[value hidden]"
_PRIVATE = re.compile(
    r"(?:^|[_.-])(?:password|passwd|passphrase|pwd|secret|token|api[_-]?key|private[_-]?key|access[_-]?key"
    r"|client[_-]?secret|rediscli_auth|redis_pass|requirepass|masterauth)(?:$|[_.-])",
    re.IGNORECASE | re.ASCII,
)
_AUTH_LINE = re.compile(
    r"""^\s*["']?(requirepass|masterauth|masteruser|aclfile|user)["']?(?=\s|$)""",
    re.IGNORECASE | re.ASCII,
)


def literal(name, value):
    """Only direct assignments go here. Do not turn a Secret reference into an override."""
    return HIDDEN if _PRIVATE.search(name) else value


def redis_line(line):
    """Hide all directive arguments including spaces, quoted values and ACLs."""
    if match := _AUTH_LINE.match(line):
        return f"{match[1].lower()} {HIDDEN}"
    return line


def redis_conf(text):
    # splitlines() also splits on vertical tabs and several Unicode characters.
    # These can occur inside arguments, where exposing a suffix would be unsafe.
    return "".join(redis_line(part) for part in re.split(r"(\r\n|[\r\n])", text))


def config_value(key, value):
    if _PRIVATE.search(key) or key.lower().endswith((".acl", ".pem", ".key")):
        return HIDDEN
    if key.lower().endswith(".conf"):
        # Mask before truncating or caching. Preserve non-authentication lines.
        return redis_conf(value)
    return value


# The lab has a small HTTP surface. Paths can contain private URL segments
# even without a query string. An omitted path must never become a mismatch.
_PROBE_PATHS = frozenset(
    {"/health/live", "/health/ready", "/healthz", "/ready", "/readyz", "/live", "/health", "/"}
)
_PROBE_PREFIX = re.compile(r"(Readiness|Liveness|Startup) probe failed: (.*)", re.DOTALL)
_REFUSED = re.compile(
    r'(?:Get "[^"\r\n]+": )?dial tcp (?:[0-9.]+|\[[A-Fa-f0-9:.]+\]|\[target\]):([1-9][0-9]{0,4}): connect: connection refused'
)
_AUTH_ERROR = re.compile(r"(AUTH failed|WRONGPASS|NOAUTH|AuthenticationError|invalid password)(?=$|[ \t:])")


def _socket(target):
    if not isinstance(target, dict):
        return {}
    port = target.get("port")
    info = {}
    if "port" in target:
        info["port"] = (
            port
            if (type(port) is int and 1 <= port <= 65535) or port in ("http", "https", "redis", "grpc")
            else HIDDEN
        )
    if target.get("host") not in (None, ""):
        info["host"] = HIDDEN
    return info


def probe(spec):
    """Summarize transport and thresholds without copying command or HTTP values."""
    if not isinstance(spec, dict):
        return {}
    out = {
        key: spec[key]
        for key in ("periodSeconds", "timeoutSeconds", "failureThreshold")
        if type(spec.get(key)) is int
    }
    if "exec" in spec:
        out["exec"] = {"command": [HIDDEN]}
    if "tcpSocket" in spec:
        out["tcpSocket"] = _socket(spec["tcpSocket"])
    if "grpc" in spec:
        out["grpc"] = _socket(spec["grpc"])
    if "httpGet" in spec:
        http = spec["httpGet"]
        item = _socket(http)
        if isinstance(http, dict):
            path = http.get("path")
            if "path" in http:
                item["path"] = path if isinstance(path, str) and path in _PROBE_PATHS else HIDDEN
            if "scheme" in http:
                scheme = http["scheme"]
                item["scheme"] = scheme if scheme in ("HTTP", "HTTPS") else HIDDEN
            headers = http.get("httpHeaders")
            if headers not in (None, []):
                item["httpHeaderCount"] = len(headers) if isinstance(headers, list) else HIDDEN
        out["httpGet"] = item
    return out


def event_message(reason, message):
    """Only fixed probe facts survive. This is not a filter for ordinary application logs."""
    if not isinstance(message, str):
        return ""
    if match := _PROBE_PREFIX.fullmatch(message):
        prefix = match[1] + " probe failed: "
        detail = match[2]
        if re.fullmatch(r"HTTP probe failed with statuscode: [1-5][0-9]{2}", detail):
            return message
        if (refused := _REFUSED.fullmatch(detail)) and int(refused[1]) <= 65535:
            return f"{prefix}dial tcp [target]:{refused[1]}: connect: connection refused"
        if error := _AUTH_ERROR.match(detail):
            return prefix + error[1]
        return prefix + HIDDEN
    if message.startswith("Container api failed liveness probe,"):
        return "Container api failed liveness probe, " + HIDDEN
    if reason in ("Unhealthy", "ProbeWarning") or re.search(
        r"\b(?:readiness|liveness|startup) probe (?:failed|errored)\b", message, re.IGNORECASE | re.ASCII
    ):
        return HIDDEN
    return message


def api_probe_targets(meta, spec):
    """Retain only nonstandard, public HTTP targets on the actual API Pod, never raw URLs."""
    containers = spec.get("containers")
    if (
        not str(meta.get("name")).startswith("api-")
        or not isinstance(containers, list)
        or len(containers) != 1
        or not isinstance(containers[0], dict)
        or containers[0].get("name") != "api"
    ):
        return {}
    container = containers[0]
    ports = container.get("ports")
    if not isinstance(ports, list) or not all(isinstance(p, dict) for p in ports):
        return {}
    named = [p for p in ports if p.get("name") == "http"]
    if len(named) != 1 or named[0].get("protocol", "TCP") != "TCP":
        return {}
    listener = named[0].get("containerPort")
    if type(listener) is not int or not 1 <= listener <= 65535:
        return {}
    targets = {}
    for key, expected in (("livenessProbe", "/health/live"), ("readinessProbe", "/health/ready")):
        item = probe(container.get(key))
        if any(k in item for k in ("exec", "grpc", "tcpSocket")):
            continue
        http = item.get("httpGet", {})
        path, port = http.get("path"), http.get("port")
        if (
            path not in _PROBE_PATHS
            or (port != "http" and type(port) is not int)
            or http.get("scheme", "HTTP") != "HTTP"
            or http.get("host")
            or http.get("httpHeaderCount")
            or (path == expected and port in ("http", listener))
        ):
            continue
        targets[key] = {"path": path, "port": port, "http_port": listener}
    return {"probe_targets": targets} if targets else {}
