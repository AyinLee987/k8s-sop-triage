"""Describe verifiable GetQuote observations for one linked unary attempt.

This narrow contract is for the local fixture's single registered service, one
unary interceptor and no fallback handler. Its caller must verify both linkage
and attempt isolation before discarding identities. It is not a trace joiner.
"""

from __future__ import annotations

_FIELDS = {
    "bound",
    "single",
    "tap",
    "registered",
    "intercepted",
    "handled",
    "method_return",
    "dispatch_return",
    "inner_client",
    "caller",
}
_UN = "Unimplemented"
_SHIPPING = "shippingservice"
_OTHER = ("paymentservice", "recommendationservice")


def _valid(v):
    if type(v) is not dict or set(v) != _FIELDS or not all(type(k) is str for k in v):
        return False
    if v["bound"] is not True or v["single"] is not True or type(v["tap"]) is not int or v["tap"] != 1:
        return False
    peer = v["registered"]
    if peer is not None and (type(peer) is not str or peer not in (_SHIPPING, *_OTHER)):
        return False
    admitted, entered = v["intercepted"], v["handled"]
    if any(c is not None and (type(c) is not int or c not in (0, 1)) for c in (admitted, entered)):
        return False
    method, dispatch = v["method_return"], v["dispatch_return"]
    for code in (v["caller"], v["inner_client"], dispatch, method):
        if code is not None and (type(code) is not str or code not in ("OK", _UN)):
            return False
    if v["caller"] is None:
        return False
    # An available return proves the callback ran. Losing its independent
    # counter is admissible, but a measured zero would contradict that return.
    seen_method = entered == 1 or method is not None
    seen_dispatch = admitted == 1 or dispatch is not None or seen_method
    return not (
        (admitted == 0 and seen_dispatch)
        or (entered == 0 and seen_method)
        or (peer in _OTHER and seen_dispatch)
    )


def review(view):
    """None means invalid/unlinked. None in an optional input means unobserved.

    Report all observed failure boundaries, including failures followed by
    recovery. Never fill gaps from an assumed single fault or from case labels.
    """
    if not _valid(view):
        return None
    return _decide(view)


def review_relay(view):
    """One verified forwarder, one backend. 'bound' must cover both hops.

    Service registration, entry and dispatch refer to the backend. A relay
    return is the status returned by the relay interceptor, not a wire receipt.
    """
    fields = _FIELDS | {"relay_tap", "relay_inner", "relay_return"}
    if type(view) is not dict or set(view) != fields or not all(type(k) is str for k in view):
        return None
    if type(view["relay_tap"]) is not int or view["relay_tap"] != 1:
        return None
    if not _valid({k: view[k] for k in _FIELDS}):
        return None
    pair = (view["relay_inner"], view["relay_return"])
    if any(s is not None and (type(s) is not str or s not in ("OK", _UN)) for s in pair):
        return None
    return {**_decide(view, pair), "relay": True}


def _decide(view, relay=None):
    peer, entered = view["registered"], view["handled"]
    method, dispatch, inner, caller = (
        view[k] for k in ("method_return", "dispatch_return", "inner_client", "caller")
    )
    if peer in _OTHER and view["intercepted"] == entered == 0:
        reach = "unregistered"
    elif entered == 0 and (view["intercepted"] == 1 or dispatch is not None):
        reach = "interceptor_only"
    elif entered == 0:
        reach = "no_method"
    elif entered == 1 or method is not None:
        reach = "method"
    else:
        reach = "unknown"

    events = []
    if method == _UN:
        events.append("method_return")
    if dispatch == _UN:
        if entered == 0:
            events.append("without_method")
        elif method == "OK":
            events.append("method_to_dispatch")
    changes = []
    if relay is not None:
        received, returned = relay
        if dispatch == "OK" and received == _UN:
            changes.append("dispatch_to_relay")
        if received == "OK" and returned == _UN:
            changes.append("relay_return")
        if returned == "OK" and inner == _UN:
            changes.append("relay_to_client")
    events.extend(changes)
    # Keep the coarser interval only if no narrower change was observed.
    if not changes and dispatch == "OK" and inner == _UN:
        events.append("dispatch_to_client")
    if inner == "OK" and caller == _UN:
        events.append("after_inner_client")
    return {"registered": peer, "reach": reach, "caller": caller, "events": events}


def describe(note):
    if note is None:
        return "先核对同一次 GetQuote 的客户端结果、唯一尝试与接收端记录。"
    parts = [f"GetQuote 调用方收到 {note['caller']}。"]
    if note.get("relay"):
        parts.append("该请求经转发服务到达后端。以下入口和服务端拦截器均指后端。")
    if note["registered"] is not None:
        parts.append(f"该接收端只注册了 {note['registered']}。")
    parts.append(
        {
            "unregistered": "未注册配送服务，拦截器和报价方法均未进入。",
            "interceptor_only": "已进入服务端拦截器，未进入报价方法。",
            "no_method": "已核实未进入报价方法。",
            "method": "已进入报价方法。",
            "unknown": "方法执行情况待核对。",
        }[note["reach"]]
    )
    texts = {
        "method_return": "报价方法返回 Unimplemented。",
        "without_method": "服务端拦截器在未调用方法时返回 Unimplemented。",
        "method_to_dispatch": "报价方法返回 OK，服务端拦截器返回 Unimplemented。",
        "dispatch_to_client": "服务端拦截器返回 OK，内层客户端收到 Unimplemented。核对两处之间的记录。",
        "dispatch_to_relay": "后端拦截器返回 OK，转发服务收到 Unimplemented。",
        "relay_return": "转发服务收到 OK，其拦截器返回 Unimplemented。",
        "relay_to_client": "转发服务的拦截器返回 OK，前端内层客户端收到 Unimplemented。",
        "after_inner_client": "内层客户端返回 OK，调用方收到 Unimplemented。核对客户端外层处理。",
    }
    parts.extend(texts[e] for e in note["events"])
    if note["caller"] == _UN and not note["events"] and note["reach"] != "unregistered":
        parts.append("尚不能定位哪一层返回错误，补查方法、拦截器和内层客户端返回状态。")
    return "".join(parts)
