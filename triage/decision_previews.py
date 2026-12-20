"""Keep one early tool preview and a separate stopped-answer review on the original path.

The summaries contain fixed categories and coordinates only. Never replay a request,
carry message text into the output, or apply a change from an archived decision.
"""

from __future__ import annotations

from triage import (
    cart_write_timing,
    catalog_answer,
    checkout_exclusions,
    currency_pair,
    currency_probe,
    decision_format,
    decision_review,
    decision_scope,
    decision_series,
    decision_text,
    diagnosis_readings,
    dispatch_budget,
    dispatch_review,
    holmes_io,
    locust_claim,
    restart_claim,
    series_attribution,
    series_followup,
)

_require = dispatch_review._require
SCOPES = ("fields", "answer", "all")
# Only these fixed public projections may cross the answer-review boundary.
EVIDENCE_FIELDS = (
    "sample_check",
    "payment_check",
    "interval_check",
    "catalog_check",
    "checkout_check",
    "probe_check",
    "currency_pair_check",
    "cart_write_check",
    "restart_check",
    "locust_check",
)


def _answer(prefix, prompt, note, *, evidence=False):
    """Only called after the complete pending decision passed unsigned review."""
    pending = {k: v for k, v in prefix[-1].items() if k != "token_count"}
    facts = decision_format.inspect(pending)
    _require(facts is not None)
    if facts["punctuation"]:
        return facts, {
            "turn": note["turn"],
            "kind": "punctuation",
            "detail": facts["punctuation"],
            "readings": diagnosis_readings.summarize(pending["content"]),
        }
    if evidence and (sample := decision_series.check(pending, note["turn"])):
        facts["sample_check"] = sample
    if evidence and (advice := series_followup.preview(prefix[:-1], pending)):
        facts["payment_check"] = advice.summary
    if evidence and (interval := series_attribution.check(pending, note["turn"])):
        facts["interval_check"] = interval
    if evidence and (question := catalog_answer.review(prefix[:-1], pending)):
        _require(question["turn"] == note["turn"])
        facts["catalog_check"] = question
    if evidence and (checkout := checkout_exclusions.review(prefix[:-1], pending)):
        _require(checkout["turn"] == note["turn"])
        facts["checkout_check"] = checkout_exclusions.public(checkout)
    if evidence and (probe := currency_probe.review(prefix[:-1], pending)):
        _require(probe["turn"] == note["turn"])
        facts["probe_check"] = probe
    if evidence and (pair := currency_pair.review(prefix[:-1], pending)):
        _require(pair["turn"] == note["turn"])
        facts["currency_pair_check"] = pair
    if evidence and (write := cart_write_timing.review(prefix[:-1], pending)):
        _require(write["turn"] == note["turn"])
        facts["cart_write_check"] = write
    if evidence and (restart := restart_claim.review(prefix[:-1], pending)):
        _require(restart["turn"] == note["turn"])
        facts["restart_check"] = restart
    if evidence and facts["scope_supported"] and (rate := locust_claim.arithmetic(pending, note["turn"])):
        facts["locust_check"] = rate
    if note.get("symptom_check"):
        candidate = decision_text.preview(prefix[:-1], pending, prompt=prompt)
        if candidate:
            symptom = note["symptom_check"]
            source = symptom["source"]
            context = candidate.summary["context"]
            _require(context["field"] == symptom["field"])
            related = {k: context[k] for k in ("preamble", "items", "report") if context[k]} if evidence else {}
            return facts, {
                "turn": note["turn"],
                "kind": "wording",
                "field": symptom["field"],
                "span": candidate.summary["span"],
                "source": {k: source[k] for k in ("issued", "returned", "visible_from", "completion_lines")},
                "error_line": source.get("error_line"),
                "preamble_lines": [r["line"] for r in context["preamble"]],
                **({"related": related} if related else {}),
            }
    return facts, None


def _tool(prefix, note):
    candidate = note["candidate"] or {}
    if candidate.get("state") != "candidate":
        return None
    position = candidate["position"]
    _require(0 < position <= len(prefix[-1]["tool_calls"]))
    earlier = sum(len(m.get("tool_calls") or ()) for m in prefix[:-1] if m["role"] == "assistant")
    return {
        "turn": note["turn"],
        "issued": earlier + position,
        "position": position,
        "kind": candidate["kind"],
        "sibling_notices": candidate["sibling_notices"],
    }


def _isolated(tool):
    return bool(tool and tool["kind"] in dispatch_budget.PROJECTIONS and tool["sibling_notices"] == 0)


def _scope_location(symptom):
    """Expose only bounded field names, observation categories, counts and original positions."""
    source = symptom["source"]
    return {
        "turn": symptom["turn"],
        "field": symptom["field"],
        "kind": source["kind"],
        "source": {k: source[k] for k in ("issued", "returned", "visible_from", "completion_lines", "omitted")},
        "error_line": source.get("error_line"),
        "measurement": dict(symptom["measurement"]),
        **({"qualified": True} if symptom.get("qualified") else {}),
    }


def inspect(messages, *, prompt=None, scope="fields", evidence=False):
    """Read a full visible history through one pending decision. Reject any invalid prefix as a whole."""
    try:
        _require(type(scope) is str and scope in SCOPES and (prompt is None or type(prompt) is str))
        _require(
            type(evidence) is bool
            and type(messages) is list
            and messages
            and messages[-1]["role"] == "assistant"
        )
        _require(holmes_io._same_json(messages, messages))
        tool = answer = None
        checks = {}
        turns = 0
        for index, msg in enumerate(messages):
            _require(type(msg) is dict and msg["role"] in ("system", "developer", "user", "assistant", "tool"))
            if msg["role"] != "assistant":
                continue
            prefix = messages[: index + 1]
            note = decision_review.review(prefix)
            turns += 1
            _require(note["state"] in ("tools", "answer") and note["turn"] == turns)
            if note["state"] == "answer":
                _require(index == len(messages) - 1)
                facts, answer = _answer(prefix, prompt, note, evidence=evidence)
                checks = {key: facts[key] for key in EVIDENCE_FIELDS if facts.get(key)}
            elif scope != "answer" and tool is None:
                proposed = _tool(prefix, note)
                if scope == "all" or _isolated(proposed):
                    tool = proposed
        # Per-turn notices are deliberately quiet between the first request
        # and the answer. A standalone checklist must still show an unresolved
        # complaint. Recheck against all messages in case it was withdrawn.
        issue = note.get("monitor_check")
        if turns > 1 and note["state"] == "tools":
            issue = decision_scope.monitor_check(messages[:-1])
        symptom = note.get("symptom_check")
        location = _scope_location(symptom) if symptom and (evidence or answer is None) else None
        return {
            "version": 1,
            **({"scope_location": location} if location else {}),
            **checks,
            "scope": scope,
            "turns": turns,
            "last": note["state"],
            **({"monitor_check": issue} if issue else {}),
            "tool": tool,
            "answer": answer,
            "wording_hint_only": bool(note.get("symptom_check") and answer is None),
        }
    except dispatch_review._INVALID:
        return None
