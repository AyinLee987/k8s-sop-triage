"""Did a visible GET /cart failure later acquire caller evidence?

A hint, an action matching its text, and a verified reply are separate
observations. This module only reads completed, checked cart experiments.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from triage import (
    cart_batches,
    cart_exclusion,
    cart_exclusion_retry,
    cart_feedback,
    cart_focus,
    cart_hint_followup,
    cart_request_review,
    cart_retry_evidence,
    cart_rpc_review,
    holmes_io,
    log_pages,
    log_preview,
    query_arguments,
    tool_coach,
)
from triage import visible_failures as vf
from triage.log_time import timestamp_ns


@dataclass(frozen=True, repr=False)
class _Hit:
    ref: dict
    params: dict
    clock: int | None
    rows: tuple[str, ...]
    targets: tuple[int, ...] = ()

    @property
    def completion(self):
        return self.rows[self.ref["completion_line"] - 1]


def _clock(params, body):
    """Require fixed, closed bounds and the formatter's verified UTC clock."""
    _, footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    if any(
        timestamp_ns(params.get(k)) is None for k in ("start_time", "end_time")
    ) or not log_pages._time_bounds(params, footer, require_closed=True):
        return None
    line = next((s for s in footer.splitlines() if s.startswith("- Query executed at: ")), None)
    return timestamp_ns(line.split()[-2]) if line else None


def _pages(data, sources):
    archive = {c["tool_call_id"]: (i, c) for i, c in enumerate(data["tool_calls"], 1)}
    messages = holmes_io.evidence_history(data)
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    # Within a visibility tie a pre-existing call must precede any reaction.
    arrivals.sort(key=lambda a: (a[0]["visible_from"], a[0]["issued"]))
    seen = set()
    for pos, req, reply in arrivals:
        if req["function"]["name"] != cart_feedback.TOOL:
            continue
        call, receipt = archive[req["id"]]
        if receipt["result"]["status"] != "success":
            continue
        if not query_arguments.receipt_consistent(receipt, req, reply):
            raise ValueError("ambiguous log receipt")
        if not (page := cart_request_review._page(req, reply)):
            continue
        params, body, text, _ = page
        ref = {"call": call, "turn": pos["turn"], "visible_from": pos["visible_from"]}
        if call in sources:
            seen.add(call)
        yield ref, params, text, _clock(params, body)
    if seen != sources:
        raise ValueError("unverified hint source")


def _collect(data, sources):
    # Keep the original single-page anchors even if a later identity
    # contradiction withdraws a previously plausible pair.
    hints, pairs = defaultdict(list), defaultdict(list)
    identities, facts, conflicts = {}, {}, set()
    for ref, params, text, clock in _pages(data, sources):
        pod = params["pod_name"]
        vf._collect(text, pod, pod, identities, facts, conflicts, check_start=True, single_stream=True)
        lines = tuple(s.removeprefix(f"{pod}/server: ") for s in text.splitlines())
        failures = [
            obs
            for obs in vf.current_page(text, params)
            if (obs.method, obs.path, obs.status) == ("GET", "/cart", 500)
        ]
        targets = tuple(obs.completion_line for obs in failures)
        for obs in failures:
            done = lines[obs.completion_line - 1]
            key = holmes_io.parse_object(done)["http.req.id"]
            cite = {**ref, "completion_line": obs.completion_line}
            if ref["call"] in sources:
                hints[key].append(_Hit(cite, params, clock, lines, targets))
            elif (group := cart_rpc_review._group(obs))[0] == "caller":
                cite.update(error_line=obs.error_line, rpc=group[1], code=group[2])
                pairs[key].append(_Hit(cite, params, clock, lines))
    for key in hints:
        # A start seen on another page can veto a pair, never complete one.
        if pairs[key] and (start := facts.get((key, vf._START))):
            began = timestamp_ns(start.get("timestamp"))
            error = timestamp_ns(facts[key, vf._ERROR].get("timestamp"))
            if began is None or error is None or began > error:
                conflicts.add(key)
    return hints, pairs, conflicts


def _focused(anchor, pair):
    """Only test expressions rebuilt from the hinted page's own validated request IDs."""
    after = pair.params
    if after["exclude_filter"] is not None or type(after["limit"]) is not int:
        return False
    scopes = [(anchor.ref["completion_line"],), anchor.targets]
    # A validated ping page contains only unpaired cart 500s. Recognize
    # exactly the frozen event batches for this page, not arbitrary subsets.
    if after["limit"] == anchor.params["limit"] and len(anchor.targets) > 2:
        raw = {i: anchor.rows[i - 1] for i in sorted(anchor.targets)}
        plans = cart_batches._partition(anchor.params, anchor.ref["call"], raw, len(raw))
        for draft in plans.batches if plans else ():
            if anchor.ref["completion_line"] in draft.completion_lines and holmes_io._same_json(
                draft.params, after
            ):
                scopes.append(draft.completion_lines)
    for indices in scopes:
        if after["limit"] < 2 * len(indices):
            continue
        originals = {i: anchor.rows[i - 1] for i in indices}
        keys = sorted(holmes_io.parse_object(row)["http.req.id"] for row in originals.values())
        ids = cart_focus._pattern(keys)
        for events_only, pattern in ((False, ids), (True, cart_focus._events_pattern(ids))):
            if len(pattern) <= 1024 and after["filter"] == pattern:
                try:
                    return cart_focus._matches(
                        (*originals.values(), *pair.rows), pattern, originals, events_only=events_only
                    )
                except cart_request_review._INVALID:
                    return False
    return False


def _method(anchor, pair):
    """Both witnesses must satisfy a known include and a known exclusion."""
    before, after = anchor.params, pair.params
    lines = (pair.rows[pair.ref["error_line"] - 1], pair.completion)
    include = cart_exclusion._literal_branches(after["filter"])
    if include:
        if any(not any(t in s.lower() for t in include) for s in lines):
            return None
    elif not (
        cart_exclusion_retry.accepts_both(after["filter"])
        and cart_exclusion_retry._admitted("\n".join(lines), after)
    ):
        return "other" if _focused(anchor, pair) else None
    if holmes_io._same_json(after, {**before, "exclude_filter": None}):
        return "open"
    if after["exclude_filter"] == cart_exclusion_retry._replacement(before):
        keep = [s for s in cart_exclusion._terms(before) if s != "ping"]
        if any(cart_retry_evidence._WORD.search(s) or any(t in s.lower() for t in keep) for s in lines):
            return None
        if holmes_io._same_json(after, {**before, "exclude_filter": after["exclude_filter"]}):
            return "narrow"
    elif after["exclude_filter"]:
        exclude = cart_exclusion._terms(after)
        if not exclude or any(t in s.lower() for t in exclude for s in lines):
            return None
    return "other"


def _result(anchors, candidates, conflict):
    if conflict:
        return {"state": "conflict"}
    if not candidates:
        return {"state": "unresolved" if any(h.clock is not None for h in anchors) else "unverified"}
    # The earliest paired page takes precedence. A later replay of known
    # evidence cannot earn new credit, even when its scope is a better match.
    pair = candidates[0]
    first = anchors[0].ref["visible_from"]
    if pair.ref["visible_from"] <= first:
        state = "already_visible"
    elif pair.ref["turn"] < first:
        state = "issued_before_hint"
    else:
        state = "recovered"
    cutoff = pair.ref["turn"] if state == "recovered" else first
    eligible = [
        h
        for h in anchors
        if h.ref["visible_from"] <= cutoff
        and h.clock is not None
        and h.completion == pair.completion
        and all(h.params[k] == pair.params[k] for k in ("pod_name", "namespace", "start_time", "end_time"))
    ]
    # A matching earlier hint cannot excuse a backwards clock relative
    # to another same-window hint already visible at issue time.
    if pair.clock is None or (state == "recovered" and any(h.clock > pair.clock for h in eligible)):
        return {"state": "unverified"}
    match = None
    for anchor in eligible:
        if method := _method(anchor, pair):
            # Prefer an exact one-field change to another eligible query.
            # Identical repeated hints still contribute only one location.
            if match is None or method != "other":
                match = {**pair.ref, "method": method, "hint_call": anchor.ref["call"]}
            if method != "other":
                break
    return {"state": state, "evidence": match} if match else {"state": "unverified"}


def followup(data):
    """Return the verified hint counters and one row per distinct hinted request.

    Only 'recovered' denotes a new same-window pair from a request issued
    after a matching hint became visible. No result implies causation, the
    absence of an error, or complete log coverage.
    """
    try:
        events = cart_hint_followup.audit(data)
        sources = {r["call"] for r in events if r["kind"] == "ping"}
        if not sources:
            return events, []
        hints, pairs, conflicts = _collect(data, sources)
        return events, [
            {"hints": [h.ref for h in anchors], **_result(anchors, pairs[key], key in conflicts)}
            for key, anchors in hints.items()
        ]
    except cart_request_review._INVALID:
        raise ValueError("cannot verify cart recovery history") from None


def audit(data):
    """Only the request-level results, never identifiers or raw log text."""
    return followup(data)[1]
