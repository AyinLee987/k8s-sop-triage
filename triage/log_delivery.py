"""Bind one private observation to its original, unaltered pinned dispatcher and text message."""

from __future__ import annotations

import json
import weakref
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from hashlib import sha256

from triage import (
    holmes_io,
    log_observer,
    log_preview,
    log_stages,
    query_arguments,
    tool_evidence,
)

_TOOL = "fetch_pod_logs"
_ACTIVE = ContextVar("log_delivery", default=None)


def _require(ok):
    if not ok:
        raise ValueError("unverified log delivery")


def _hash(values):
    return sha256(
        json.dumps(values, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    ).digest()


def _fields(obj):
    declared = vars(obj)
    extra = getattr(obj, "model_extra", None)
    if extra is None:
        return declared
    _require(type(extra) is dict and not extra.keys() & declared.keys())
    return {**declared, **extra}


def _checked_result(call, cid):
    outer = _fields(call)
    inner = _fields(call.result)
    _require(
        outer.get("result") is call.result and query_arguments._single_receipt({**outer, "result": inner})
    )
    _require(call.tool_call_id == cid and call.tool_name == _TOOL)
    _require(not outer.keys() & {"data", "status", "error", "return_code", "images"})
    for layer in (outer, inner):
        _require(layer.get("id", cid) == cid)
        _require(layer.get("tool_call_id", cid) == cid and layer.get("tool_name", _TOOL) == _TOOL)
        _require(layer.get("role", "tool") == "tool" and layer.get("name", _TOOL) == _TOOL)


def _read(request):
    cid = request.id
    fn = request.function
    raw = fn.arguments
    _require(type(cid) is str and 0 < len(cid) <= 256 and cid == cid.strip())
    _require(fn.name == _TOOL and type(raw) is str and len(raw) <= 8192)
    provided = _fields(request)
    _require(provided.get("function") is fn)
    fields = {**provided, "function": _fields(fn)}
    _require(fields.get("id") == cid and fields["function"].get("arguments") == raw)
    _require(query_arguments._unambiguous(fields, {}))
    params = holmes_io.parse_object(raw)
    _require(params.keys() <= log_stages._FIELDS)
    expected = {k: params.get(k) for k in log_stages._FIELDS}
    _require(log_stages._scope(expected))
    return _hash([cid, fn.name, raw]), expected


def _body(result):
    status = getattr(result.status, "value", result.status)
    _require(status in ("no_data", "success") and result.error is None)
    images = getattr(result, "images", None)
    _require(images is None or (type(images) is list and not images))
    _require(type(result.return_code) is int and result.return_code == 0)
    _require(type(result.data) is str and not log_preview.clipped(result.data))
    return _hash(
        [
            status,
            result.params,
            result.return_code,
            result.error,
            images,
            sha256(result.data.encode()).hexdigest(),
        ]
    )


@dataclass
class _Observation:
    entries: list
    sources: bool
    window: bool
    cart_rows: object = None


def observe(
    fetch,
    *,
    omitted_levels=False,
    payment_entries=False,
    excluded_events=False,
    cart_completions=False,
    current_evidence=False,
    window_bounds=False,
):
    """Wrap the hash-verified unbound tool method. Outside dispatch, pass straight through."""

    @wraps(fetch)
    def wrapped(self, params):
        active = _ACTIVE.get()
        if active is None:
            return fetch(self, params)
        entries = active.entries
        response, note = log_observer.profile(
            fetch,
            self,
            params,
            omitted_levels=omitted_levels,
            payment_entries=payment_entries,
            excluded_events=excluded_events,
            cart_completions=cart_completions,
            cart_rows=active.cart_rows if cart_completions else None,
            current_evidence=current_evidence,
            window_bounds=window_bounds if active.window else False,
            source_status=window_bounds is True and active.sources,
        )
        try:
            entry = (
                (weakref.ref(response), _body(response), json.dumps(note, allow_nan=False)) if note else None
            )
        except Exception:  # noqa: BLE001 - observation must not change the backend reply
            entry = None
        entries.append(entry)
        return response

    return wrapped


@dataclass(frozen=True, repr=False)
class Receipt:
    """Call-local only. No raw arguments, output, clock values or identifiers retained."""

    _request: weakref.ReferenceType
    _call: weakref.ReferenceType
    _result: weakref.ReferenceType
    _request_digest: bytes
    _response_digest: bytes
    _note: str

    def visible(self, request, call, message):
        """Return a new aggregate only after the exact pinned text envelope has survived."""
        try:
            _require(self._request() is request and self._call() is call and self._result() is call.result)
            _checked_result(call, request.id)
            _require(
                self._request_digest == _read(request)[0] and self._response_digest == _body(call.result)
            )
            _require(type(message) is dict and message.keys() == {"tool_call_id", "role", "name", "content"})
            _require(
                message["tool_call_id"] == request.id
                and message["role"] == "tool"
                and message["name"] == _TOOL
            )
            metadata = {"tool_name": _TOOL, "tool_call_id": request.id}
            header = (
                tool_evidence._ECHO
                + json.dumps(call.result.params)
                + tool_evidence._END
                + tool_evidence._META
                + json.dumps(metadata)
            )
            text = message["content"]
            _require(type(text) is str and len(text) == len(header) + len(call.result.data))
            _require(text.startswith(header) and text.endswith(call.result.data))
            return json.loads(self._note)
        except Exception:  # noqa: BLE001 - no fallback to a different source of evidence
            return None


def dispatch(invoke, request, *args, **kwargs):
    """Invoke the bound dispatcher once. Never rewrite the result or call a serializer here."""
    return dispatch_if(None, invoke, request, *args, **kwargs)


def dispatch_if(predicate, invoke, request, /, *args, **kwargs):
    """An unobserved call still isolates any outer observation in this context."""
    return _dispatch(False, predicate, invoke, request, args, kwargs)


def dispatch_sources(predicate, invoke, request):
    """Capture both reader outcomes. A predicate may narrow only the time check."""
    return _dispatch(True, predicate, invoke, request, (), {})


def _dispatch(sources, predicate, invoke, request, args, kwargs, *, cart_rows=None):
    entries = []
    try:
        before, params = _read(request)
        selected = predicate is None or predicate(params.copy()) is True
        active = _Observation(entries, sources, selected, cart_rows) if selected or sources else None
    except Exception:  # noqa: BLE001 - unsupported requests keep the original behavior
        active = None
    token = _ACTIVE.set(active)
    try:
        call = invoke(request, *args, **kwargs)
    finally:
        _ACTIVE.reset(token)
    try:
        if not entries or len(entries) != 1 or not entries[0]:
            return call, None
        original, digest, note = entries[0]
        _require(original() is call.result and digest == _body(call.result))
        _checked_result(call, request.id)
        _require(before == _read(request)[0])
        _require(holmes_io._same_json(call.result.params, params))
        return call, Receipt(weakref.ref(request), weakref.ref(call), original, before, digest, note)
    except Exception:  # noqa: BLE001 - dispatch already happened, never re-enter
        return call, None
