"""One decision from a fixed visible prefix. No tools, free text from the assistant or historical grades."""

from __future__ import annotations

import hashlib
import json

from triage import holmes_io, query_review, tool_coach, tool_followup


def require(ok):
    if not ok:
        raise ValueError("unverified decision replay")


def digest(value):
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(raw.encode("utf8")).hexdigest()


def _cuts(history):
    """The eventual length selects this retrospective stratum. No suffix enters the coach."""
    require(
        history
        and history[-1]["role"] == "assistant"
        and not history[-1].get("tool_calls")
    )
    require([m["role"] for m in history[:2]] == ["system", "user"])
    require(all(m["role"] in ("assistant", "tool") for m in history[2:]))
    positions = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    # Under this contract every earlier turn has at least two requests
    # remaining. Do not silently miss an earlier cut on a chat-only turn.
    require(all(history[i].get("tool_calls") for i in positions[:-1]))
    for index in positions[-2:]:
        prefix = history[:index]
        later = sum(len(m.get("tool_calls") or []) for m in history[index:])
        if later > 1 or prefix[-1]["role"] != "tool":
            continue
        notes = (*tool_coach.advise(prefix), *tool_coach.advise_query_arguments(prefix))
        if notes:
            yield index, notes


def freeze(history):
    """Return the first qualifying prefix per investigation, before any access to the answer text."""
    requests, replies = holmes_io.completed_tools(history)
    require(requests.keys() == replies.keys())
    selected = next(_cuts(history), None)
    if selected is None:
        return None
    cut, notes = selected
    base = evidence(history[:cut])
    advice = [
        {"issued": item.summary["issued"], "review": tool_coach.describe(item)}
        for item in notes
    ]
    require(all(1 <= a["issued"] <= len(base["events"]) for a in advice))
    return cut, base, advice


def evidence(prefix):
    """Release only one visible user problem and complete tool messages in issue order."""
    require([m["role"] for m in prefix[:2]] == ["system", "user"])
    require(prefix[-1]["role"] == "tool")
    require(all(m["role"] in ("assistant", "tool") for m in prefix[2:]))
    holmes_io.completed_tools(prefix)
    events = []
    for pos, req, reply in tool_coach._arrivals(prefix, latest_only=False):
        fn = req["function"]
        require(
            pos["issued"] == len(events) + 1
            and reply.get("name") == fn["name"]
            and type(fn["arguments"]) is str
            and type(reply["content"]) is str
        )
        events.append(
            {
                "issued": pos["issued"],
                "turn": pos["turn"],
                "tool": fn["name"],
                "arguments": fn["arguments"],
                "reply": reply["content"],
            }
        )
    require(len(events) == sum(len(m.get("tool_calls") or []) for m in prefix))
    require(type(prefix[1]["content"]) is str and prefix[1]["content"].strip())
    return {"question": prefix[1]["content"], "events": events}


def reveal(history, archive, cut, decision):
    """Deliver only the exact one next request, never an earlier, later or approximate response."""
    require(type(decision) is dict)
    if holmes_io._same_json(decision, {"stop": True}):
        return {"status": "stopped"}
    require(
        decision.keys() == {"tool", "params"}
        and type(decision["params"]) is dict
        and type(decision["tool"]) is str
        and decision["tool"].strip()
    )
    batch = history[cut].get("tool_calls") or []
    if not batch:
        return {"status": "unavailable"}
    require(
        len(batch) == 1 and not any(m.get("tool_calls") for m in history[cut + 1 :])
    )
    req = batch[0]
    fn = req["function"]
    params = query_review._object(fn["arguments"])
    if fn["name"] != decision["tool"] or not holmes_io._same_json(
        params, decision["params"]
    ):
        return {"status": "unavailable"}
    requests, replies = holmes_io.completed_tools(history)
    cid = req["id"]
    indexes = [i for i, call in enumerate(archive, 1) if call["tool_call_id"] == cid]
    require(len(indexes) == 1 and len(archive) == len(requests))
    require(
        tool_followup._verified(
            {"tool_calls": archive}, requests, replies, indexes[0], params
        )
    )
    return {"status": "delivered", "reply": replies[cid]["content"]}
