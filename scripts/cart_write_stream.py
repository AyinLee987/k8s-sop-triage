"""Run fixed local AddItem evidence through pinned Holmes and its real log formatter.

The provider is scripted. The source tree and installed packages stay untouched.
No model, cluster, queued call or historical investigation is used.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from functools import partial
from itertools import product
from pathlib import Path
from unittest.mock import patch

from scripts import decision_log_first as first
from scripts import dispatch_stream_case as case
from scripts import log_stages_repro as pages
from triage import (
    cart_write_qualification,
    decision_preview_observer,
    dispatch_response,
    holmes_io,
    log_precision,
    turn_replay,
)

_require = case.loop._require
_CART = "cartservice-abcdef123-fghij"
_FRONT = "frontend-123abcdef-zxywv"
_GROUP = "购物车每次调用（GetCart、EmptyCart、含 AddItem）稳定多出约 208–394ms"
_CASES = (
    "entry",
    "missing",
    "post",
    "failed_post",
    "qualified",
    "compared",
    "second",
    "scalar",
    "empty",
    "redirect",
)
_LOG = case.loop._LOG


def _answer(kind):
    reason = {
        "qualified": "有加购入口，无法确定加购慢了多少",
        "compared": "GetCart 比 AddItem 慢 300ms",
        "scalar": "加购慢了 300ms",
    }.get(kind, _GROUP)
    item = {
        "object": "boutique/pod/" + _CART,
        "role": "primary",
        "mechanism": "unknown",
        "cause": reason,
        "evidence": ["入口与读取分开核对"],
        "alternatives": [],
    }
    return json.dumps(
        {
            "root_causes": [item],
            "not_causes": [],
            "unexplained": [],
            "explanation": "另有 AddItem 的计时判断" if kind == "second" else "前端的耗时仍需分段核实。",
        },
        ensure_ascii=False,
    )


def _wire(api, kind):
    def done(ms, method, path, status):
        return json.dumps(
            {
                "message": "request complete",
                "http.req.id": f"opaque-{ms}",
                "http.req.method": method,
                "http.req.path": path,
                "http.resp.status": status,
                "http.resp.took_ms": 18,
                "timestamp": pages.pinned._at(ms),
            }
        )

    def render(pod, events, include):
        params = {
            "namespace": "boutique",
            "pod_name": pod,
            "start_time": pages.pinned._at(0),
            "end_time": pages.pinned._at(1000),
            "filter": include,
            "exclude_filter": None,
            "limit": 12,
        }
        text = "\n".join(f"[{pod}/server] {pages.pinned._at(ms)} {value}" for ms, value in events)
        return pages.render_wire(api, params, text, clock=pages._Clock)

    entry = "AddItemAsync called with userId=opaque-user, productId=opaque-product, quantity=2"
    timing = [(300, done(300, "GET", "/cart", 200)), (400, done(400, "POST", "/cart/checkout", 200))]
    if kind in ("post", "failed_post"):
        timing.append((500, done(500, "POST", "/cart", 500 if kind == "failed_post" else 302)))
    if kind == "redirect":
        timing.append((600, done(600, "GET", "/product/item", 200)))
    return {
        "entry": render(_CART, [(200, entry)], "unknown" if kind == "missing" else "AddItemAsync"),
        "front": render(_FRONT, timing, "unmatched" if kind == "empty" else "request complete"),
    }


class _Capture(decision_preview_observer.PreviewObserver):
    """Inspect the actual SDK object before the host appends it. Never replace it."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.draft = None
        self.tool_checks = 0

    def choose(self, history, message, **options):
        before = deepcopy(message.model_dump())
        chosen = super().choose(history, message, **options)
        _require(chosen is message and holmes_io._same_json(before, message.model_dump()))
        _require(self.latest and not self.alert)
        if self.latest["state"] == "tools":
            _require(not self.cart_write_check and not self.draft)
            self.tool_checks += 1
        elif self.cart_write_check:
            wire = dispatch_response._snapshot(message)[0]
            proposal = cart_write_qualification.preview(history, wire)
            if proposal:
                _require(proposal.content != wire["content"] and proposal.summary["state"] == "review_only")
                _require("无法确定加购耗时增量" in proposal.content)
                self.draft = proposal.summary
        _require(holmes_io._same_json(before, message.model_dump()))
        return chosen


def _arm(ctx, original, wire, kind, shape, reverse, mode, *, selector=None, expected_answer=None):
    api = case.mixed.coach_dispatch._dispatcher(ctx.source)
    requests = {k: case.mixed._call(k, _LOG, params) for k, (params, _, _) in wire.items()}
    groups = {
        "together": [["entry", "front"]],
        "serial": [["entry"], ["front"]],
        "late": [["front"], ["entry"]],
    }[shape]
    batches = [{"role": "assistant", "tool_calls": [requests[key] for key in group]} for group in groups]
    before = deepcopy(batches)
    reads = []

    def fetch(params):
        (key,) = [k for k, (target, _, _) in wire.items() if holmes_io._same_json(params.model_dump(), target)]
        _require(key not in reads)
        reads.append(key)
        args, status, text = wire[key]
        return api.structured_type(status=status, return_code=0, params=args, data=text)

    def verify(request, reply, client):
        label = request["id"]
        args, status, text = wire[label]
        result = client["result"]
        return (
            label == reply["tool_call_id"] == client["tool_call_id"]
            and reply["name"] == client["tool_name"] == _LOG
            and holmes_io._same_json(holmes_io.parse_object(request["function"]["arguments"]), args)
            and holmes_io._same_json(result["params"], args)
            and result["status"] == status
            and result["data"] == text
            and turn_replay.visible_body(args, reply, _LOG) == ("verified", text)
        )

    def reject(*_args, **_options):
        raise ValueError("unexpected external read")

    log = api.invoke.__self__.tool_executor.get_tool_by_name(_LOG)
    with patch.object(log._toolset, "fetch_pod_logs", fetch):
        env, records = case.run(
            original if mode == "original" else ctx.program,
            ctx.count,
            "observe",
            api,
            reject,
            batches,
            batches,
            reverse=reverse,
            verify_receipt=verify,
            selector=selector if selector is not None else partial(_Capture, evidence=mode == "review"),
            expected_answer=expected_answer,
            answer=_answer(kind),
        )
    _require(holmes_io._same_json(batches, before) and reads == env.schedule and set(records) == set(wire))
    _require(not api.counts.errors and not api.counts.warnings and not api.counts.backend_calls)
    active = mode == "review"
    question = active and kind in ("entry", "second", "scalar", "redirect")
    draft = active and kind in ("entry", "redirect")
    if mode == "original":
        _require(env.guard is None)
    else:
        guard = env.guard
        _require(not guard.active and guard.tool_checks == len(groups) and guard.observed == len(groups) + 1)
        _require(bool(guard.cart_write_check) == question and bool(guard.draft) == draft)
        if question:
            (e,) = guard.cart_write_check["entries"]
            (p,) = guard.cart_write_check["pages"]
            for ref, key in ((e, "entry"), (p, "front")):
                _require(
                    (ref["issued"], ref["returned"]) == (env.starts.index(key) + 1, env.schedule.index(key) + 1)
                )
        _require(
            all(k not in repr(vars(guard)) for k in ("opaque-user", "opaque-product", _CART, _FRONT, _GROUP))
        )
    # Each isolated Holmes loader defines its own str enum. Verify the original
    # type before comparing the serialized values across independent modules.
    completed = deepcopy(env.completed)
    status_type = type(api.structured_type(status="success").status)
    for receipt in completed:
        status = receipt["result"]["status"]
        _require(type(status) is status_type and type(status.value) is str)
        _require(status.value in ("success", "no_data"))
        receipt["result"]["status"] = status.value
    return (env.history, completed, env.starts, reads), Counter(
        loops=1,
        reads=len(reads),
        decisions=len(env.inputs),
        tools=len(groups),
        answers=1,
        questions=int(question),
        drafts=int(draft),
        reversed_batches=int(shape == "together" and reverse),
    )


def reproduce(source, logs_source, cache_source, *, kinds=_CASES, layouts=None):
    ctx = first._context(source, logs_source, cache_source)
    original = case.loop._compile(source, False)
    totals = {m: Counter() for m in ("original", "observe", "review")}
    if layouts is None:
        layouts = (("together", False), ("together", True), ("serial", False), ("late", False))
    for kind, (shape, reverse) in product(kinds, layouts):
        wire = _wire(ctx.logs, kind)
        matched = None
        for mode, counts in totals.items():
            current, one = _arm(ctx, original, wire, kind, shape, reverse, mode)
            if matched is None:
                matched = deepcopy(current)
            _require(holmes_io._same_json(list(current), list(matched)))
            counts.update(one)
    return {
        "version": 1,
        "holmes_ref": log_precision.SHA,
        "dependencies": case.loop._VERSIONS,
        "model_calls": 0,
        "edits_sent": 0,
        "per_arm": totals,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "logs-source", "cache-source", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        result = reproduce(args.source, args.logs_source, args.cache_source)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, sort_keys=True, indent=2, allow_nan=False) + "\n")
        print(json.dumps(result["per_arm"], sort_keys=True))
    except Exception:  # noqa: BLE001 - never echo a simulated request or credentials
        parser.exit(2, "Could not confirm the local cart timing stream.\n")


if __name__ == "__main__":
    main()
