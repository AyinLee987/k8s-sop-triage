"""Optional null selectors in two current Service decisions, no stored data or real tools."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

import service_action_reader as actions

from scripts import service_label_dispatch as trial
from triage import (
    coach_feedback,
    decision_pair,
    jq_fallback,
    query_preflight,
    service_label_draft,
    tool_coach,
)

_require = trial._require
_EXPR = '.items[] | {x: .metadata.name // "fallback"}'


def _compact(request, reply=None):
    fn = request["function"]
    before = fn["arguments"]
    values = json.loads(before)
    keys = {k for k in ("label_selector", "field_selector") if values.get(k) is None}
    _require(keys and keys <= values.keys())
    fn["arguments"] = json.dumps({k: v for k, v in values.items() if k not in keys})
    if reply is not None:
        _require(reply["content"].count(before) == 1)
        reply["content"] = reply["content"].replace(before, fn["arguments"], 1)


def _batch(name, probe, compact, reverse):
    _, _, prefix, _ = actions._page("example", name, probe % 3, "aligned", False)
    if probe == 3:
        # Keep only a scoped Service query, now with an ungrouped fallback.
        batch, reply = prefix[:2]
        batch["tool_calls"] = batch["tool_calls"][:1]
        old = batch["tool_calls"][0]["function"]["arguments"]
        actions._expr(batch, 0, _EXPR)
        header, sep, body = reply["content"].partition('{"scope":')
        data = json.loads(sep + body)
        diagnostic = jq_fallback._DIAGNOSTIC + "\n" + _EXPR + "   \njq: 1 compile error"
        data.update(results=[], matches_found=0, total_items_processed=0, stderr=diagnostic)
        reply["content"] = header.replace(old, batch["tool_calls"][0]["function"]["arguments"]) + json.dumps(
            data
        )
        prefix = [batch, reply]
    if compact:
        for req, reply in zip(prefix[0]["tool_calls"], prefix[1:], strict=True):
            _compact(req, reply)
    if reverse:
        prefix[1:] = reversed(prefix[1:])
    return prefix


def _measure(name, probe, compact, reverse):
    h = _batch(name, probe, compact, reverse)
    before = deepcopy(h)
    req = h[0]["tool_calls"][-1]
    reply = next(m for m in h[1:] if m["tool_call_id"] == req["id"])
    reason = "jq_fallback" if probe == 3 else "address_index"
    issue = "jq_syntax" if probe == 3 else "jq_index"
    risk = query_preflight.risk(req, len(h) - 1, 1)
    advice = tool_coach.advise(h)
    pair = decision_pair.inspect(h)
    _require(h == before and pair is not None)
    confirmed = pair["matches"]
    if advice:
        (note,) = advice
        _require(note.summary["code"] == issue)
        if probe != 3:
            _require(note.params.keys() == json.loads(req["function"]["arguments"]).keys())
    if confirmed:
        (item,) = confirmed
        _require(item["support"] == "specific" and item["diagnostic"] == issue and item["issued"] == len(h) - 1)
    count = Counter(cases=1, risk=int(risk == reason), advice=len(advice), paired=len(confirmed))
    for mode in coach_feedback.MODES:
        count[mode] = int(bool(coach_feedback.hint(req, reply, mode=mode)))
    if probe != 3:
        pending = trial._batch(name, "retry", False)
        if compact:
            _compact(pending["tool_calls"][0])
        draft = service_label_draft.prepare([*h, pending])
        count["label"] = int(draft.state == "ready")
        if draft.message:
            expect = trial._batch(name, "retry", True)
            if compact:
                _compact(expect["tool_calls"][0])
            _require(draft.message == expect)
    return count


def collect():
    sums = {}
    for name in trial.backend._PORTS:
        for probe in range(4):
            for compact in (False, True):
                counts = _measure(name, probe, compact, False)
                _require(counts == _measure(name, probe, compact, True))
                code = ("service" if probe == 3 else "slice") + ("_compact" if compact else "_explicit")
                sums.setdefault(code, Counter()).update(counts)
    return {"version": 1, "synthetic": True, "totals": sums}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
