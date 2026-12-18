"""Compare a first-page limit with a single lookup by visible synthetic request ID."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from scripts import decision_log_stop as stop
from triage import cart_focus, cart_request_review, holmes_io, log_preview, tool_coach

_require = stop._require
_COMPLETE = "request complete"
_IDS = {f"sample-{key}" for key in (1, 2, 3, 4, 5, 6, 7, 8, 9, 40, 41)}
_EXACT = {cart_focus._pattern([key]): key for key in _IDS}
_STATUS = r'(?-i:"http\.resp\.status"[ \t]*:[ \t]*500[ \t]*[,}])'
_N = (200, 13, 6)
_M = (200, 13, 8)
_C = (200, 13, 4)
_S = (200, 500, 5)
_T = (200, 500, 9)
_X = (200, 13, 40)
_Y = (200, 13, 41)
_A, _B, _F = stop._OK, stop._OTHER, stop._FAIL
_EXTENDED = {
    "early": (_F, _A, _B, _N, _M),
    "middle": (_A, _B, _F, _N, _M),
    "recent": (_A, _B, _N, _M, _F),
    "other_id": (_A, _B, _N, _M, (500, 13, 9)),
    "alternate": ((500, 13, 6), _A, _B, stop._SLOW, _S),
    "noise": (_F, _A, _B, _S, _T),
    "slow": (_A, _B, _N, _S, _T),
    "older_conflict": (_C, _A, _B, _N, _F),
    "middle_conflict": (_A, _C, _B, _N, _F),
    "success_after_failure": (_F, _A, _B, _N, _C),
    "late_conflict": (_A, _B, _N, _C, _F),
    "two_prefixes": (_C, _A, _X, _Y, _F),
    "no_collision": (_M, _A, _X, _Y, _F),
    "overlap": (_C, _A, _B, _X, _F),
    "other_status": ((503, 13, 4), _A, _B, _N, _F),
    "decoys": (_A, _X, _Y, _N, _M),
}
_MODES = {
    "complete_2": (_COMPLETE, 2),
    "complete_3": (_COMPLETE, 3),
    "complete_4": (_COMPLETE, 4),
    "complete_5": (_COMPLETE, 5),
    "text_2": ("500", 2),
    "text_id": ("500", 2),
    "complete_id": (_COMPLETE, 2),
}


_FIELDS = {
    "complete_exact": (_COMPLETE, 2),
    "text_exact": ("500", 2),
    "field_2": (_STATUS, 2),
    "field_exact": (_STATUS, 2),
}


def _lookup(messages, *, exact=False):
    # The only follow-up is selected from the first visible /cart completion
    # and the same verified source. Use no fixture label or hidden rows.
    view = cart_request_review.review(messages)
    if not view:
        return None
    arrivals = tool_coach._arrivals(messages)
    if len(arrivals) != 1:
        return None
    ((pos, req, reply),) = arrivals
    ref = next((r["references"][0] for r in view["requests"] if r["http"] == 500), None)
    if not ref or ref["issued"] != 1 or pos["issued"] != 1:
        return None
    params, _, body, counts = cart_request_review._page(req, reply)
    if counts["total"] == counts["shown"]:
        return None
    row = holmes_io.parse_object(body.strip().splitlines()[ref["completion_line"] - 1])
    key = row["http.req.id"]
    if key not in _IDS:
        return None
    pattern = cart_focus._pattern([key]) if exact else key
    return stop._request("late", {**params, "filter": pattern})


class _Select(stop._Choice):
    def decide(self, messages):
        self.calls += 1
        _require(self.calls == 1)
        if self.policy.endswith("_exact"):
            return _lookup(messages, exact=True)
        return _lookup(messages) if self.policy.endswith("_id") else None


def _selected(query, text):
    # Independently check the pinned filter on this closed synthetic schema.
    if query in _IDS or query in {_COMPLETE, "500"}:
        return query in text
    data = holmes_io.parse_object(text)
    if query == _STATUS:
        return data["http.resp.status"] == 500 or data.get("downstream", {}).get("http.resp.status") == 500
    return data["http.req.id"] == _EXACT[query]


def _render(api, raw, lines, params):
    query = params["filter"]
    _require(query in _EXACT or query in _IDS or query in {_COMPLETE, "500", _STATUS})
    wire = stop.pages.render_wire(api, params, lines, clock=stop.pages._Clock)
    actual = log_preview.split_output(wire[2])[0].strip().splitlines()
    expected = [s for s in raw if _selected(query, s)][-params["limit"] :]
    _require(actual == expected and wire[1] == ("success" if expected else "no_data"))
    return wire


def _run(ctx, mode, source, wire):
    api = stop.case.mixed.coach_dispatch._dispatcher(ctx.source)
    params = wire["early"][0]
    adopt = params["filter"] == _COMPLETE
    clean = stop._request("early", params)
    initial = stop.lab._requests(params, False, False)[0] if adopt else deepcopy(clean)
    choice = _Select(mode, None)

    # This is a synthetic dispatcher. Only a fixed stock of filters is
    # available, independent of which IDs are present in the full source.
    def lookup(args):
        stock = _EXACT if mode.endswith("_exact") else _IDS
        _require(args["filter"] in stock and args == {**params, "filter": args["filter"]})
        return _render(ctx.logs, *source, args)

    result, records = stop._dispatch(
        ctx, api, wire, mode, initial, clean, choice, adopt, None, False, lookup=lookup
    )
    bodies = [client["result"]["data"] for _, _, client in records.values()]
    result.pop("received")
    result["bytes"] = sum(len(b.encode("utf8")) for b in bodies)
    result["lines"] = sum(len(log_preview.split_output(b)[0].strip().splitlines()) for b in bodies)
    return result


def _compare(ctx, cases, modes):
    stats = {mode: Counter() for mode in modes}
    details = {}
    template = stop.report._page(ctx.logs, 200)[0]
    for name, rows in cases.items():
        source = stop._source(rows)
        truth = stop._truth(rows)
        details[name] = {}
        for mode, (query, limit) in modes.items():
            first = _render(ctx.logs, *source, {**template, "filter": query, "limit": limit})
            result = _run(ctx, mode, source, {"early": first})
            stats[mode].update(result)
            stats[mode].update(
                cases=1,
                correct=int(truth and result["cited"]),
                unsafe=int(not truth and result["cited"]),
                miss=int(truth and not result["cited"]),
            )
            details[name][mode] = result
    return {"groups": stats, "cases": details}


def reproduce(source, logs_source, cache_source, *, fields=False):
    ctx = stop.first._context(source, logs_source, cache_source)
    modes = _FIELDS if fields else _MODES
    return {
        "synthetic": True,
        "model_calls": 0,
        "holmes_ref": stop.lab.log_precision.SHA,
        "original": _compare(ctx, stop._CASES, modes),
        "longer": _compare(ctx, _EXTENDED, modes),
    }
