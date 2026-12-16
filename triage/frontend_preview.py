"""Local preview of one validated frontend body. Never infer omitted requests or rebuild a tool history."""

from __future__ import annotations

from hashlib import sha256

from triage import log_pages, log_preview, visible_failures
from triage.holmes_io import parse_object
from triage.trajectory import _current_app


def failures(body, params):
    """Same-page evidence only. Keep request identifiers inside the comparing process."""
    lines = body.splitlines()
    statuses, paired = set(), set()
    for item in visible_failures.current_page(body, params):
        if item.status < 500:
            continue
        line = lines[item.completion_line - 1].removeprefix(params["pod_name"] + "/server: ")
        req = parse_object(line)["http.req.id"]
        statuses.add(req)
        if item.error_line is not None:
            paired.add(req)
    return statuses, paired


def _protected(lines):
    # Keep every observed failure or slow completion and any competing events
    # for the same request. In particular, dropping a conflicting 200 can
    # manufacture a seemingly unique error/500 pair on the shortened page.
    keep, groups, protected = set(), {}, set()
    for i, line in enumerate(lines):
        if not line.lstrip().startswith("{"):
            keep.add(i)
            continue
        item = parse_object(line)
        kind, request = item.get("message"), item.get("http.req.id")
        important = kind == "request error" or bool(log_preview.log_signals(line))
        if kind == "request complete":
            duration = log_preview.latency(item)
            code = str(item.get("http.resp.status"))
            important |= not (code.isascii() and len(code) == 3 and code.isdigit() and "200" <= code < "400")
            important |= not 0 <= duration < 180
        if isinstance(request, str) and request:
            groups.setdefault(request, []).append(i)
            if important:
                protected.add(request)
        if important:
            keep.add(i)
    for request in protected:
        keep.update(groups[request])
    return keep


def select(body, params, limit):
    """A soft line target. Full text wins on ambiguous provenance, a changed verdict or no byte saving."""
    if type(limit) is not int or limit < 1:
        raise ValueError("invalid preview limit")
    lines = body.splitlines(keepends=True)
    payload = body.encode()
    digest = sha256(payload).digest()
    size = len(lines)
    full = log_preview.Page(digest, tuple(range(size)), size)
    if (
        size <= limit
        or len(payload) > 1024 * 1024
        or not isinstance(params, dict)
        or not _current_app(params)
        or "LOG QUERY METADATA" in body
        or not visible_failures._single_origin(body, params)
        or not log_pages._frontend_scope(body, params)
        or any(line.startswith(params["pod_name"] + "/server: ") for line in lines)
    ):
        return full
    try:
        indexes = _protected(lines)
        if len(indexes) < limit:
            for index in log_preview._order(lines, "diverse"):
                indexes.add(index)
                if len(indexes) == limit:
                    break
        if len(indexes) == size:
            return full
        page = log_preview.Page(digest, tuple(sorted(indexes)), size, include_counts=True)
        if len(page.extract(body).encode()) >= len(payload):
            return full
        shown = "".join(lines[i] for i in page.indexes)
        if failures(body, params) != failures(shown, params):
            return full
        return page
    except (ValueError, RecursionError, OverflowError):
        return full
