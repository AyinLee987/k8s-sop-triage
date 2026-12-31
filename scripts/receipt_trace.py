"""Replay the R370 receipt protocol against deliveries and issued operation records."""

import json
import re

from scripts import receipt_gate as gate
from scripts import ticket_probe_archive as source

h, need = source.h, source.need


def aim(call):
    words = call["op"].split()
    if words[0] != "logs":
        return "resource"
    service = words[1].rsplit("-", 2)[0]
    return service if service in gate.SERVICES else "unknown"


def packet_hash(form):
    return gate.sha(json.dumps(form, ensure_ascii=False, sort_keys=True))


def channel(arm, stream, events, issued, registered, *, submitted):
    """Treat rejected calls as attempts, never as information received after the gate."""
    need(arm in ("A", "B", "C"))
    first = None
    pages = {}
    previous = 0
    for index, (call, wire, reply) in enumerate(stream, 1):
        need(call["n"] == index and previous <= wire["began"] <= wire["encoded"])
        previous = wire["encoded"]
        need(call["op"].split() == wire["command"] and wire["error"] == (reply is None))
        if reply is not None:
            need(wire["sha"] == reply["sha"] == gate.sha(reply["data"]))
            if first is None:
                pages[index] = reply["data"]
                if gate.business(" ".join(wire["command"]), reply["data"]):
                    first = index
    if arm == "A":
        need(not events and issued is registered is None)
        return first, None, 0, 0
    need(bool(issued) == (first is not None))
    if issued:
        w = stream[first - 1][1]
        need(issued["step"] == first and issued["digest"] == w["sha"])
        need(re.fullmatch("[a-f0-9]{24}", issued["receipt"]))
        need(w["began"] <= issued["at"] <= w["encoded"])
        if not registered:
            need(not submitted and len(stream) == first)
    if registered:
        need(issued and issued["receipt"] != registered["permit"])
        need(re.fullmatch("[a-f0-9]{24}", registered["permit"]))
        need(issued["at"] == registered["issued"] <= registered["at"])
        refs = gate.validate(arm, registered["form"], issued, pages)
        need(refs == registered["citations"])
    index = 0
    at = 0
    accepted = None
    denied = invalid = 0
    for row in events:
        need(at <= row["arrived"] <= row["encoded"])
        at = row["encoded"]
        if row["index"] is None:
            need(row["parts"] == 1)
            if row["error"]:
                if row["method"] == "inspect":
                    denied += 1
                else:
                    invalid += 1
                continue
            need(row["method"] == "record" and registered and accepted is None)
            need(first == index and row["arrived"] <= registered["at"] <= at)
            need(row["args"] == packet_hash(registered["form"]))
            need(row["body"] == gate.sha(json.dumps({"permit": registered["permit"]})))
            accepted = at
            continue
        index += 1
        need(row["method"] == "inspect" and row["index"] == index <= len(stream))
        _, wire, reply = stream[index - 1]
        need(row["arrived"] <= wire["began"] <= wire["encoded"] <= at)
        need(row["parts"] == (2 if first == index else 1))
        need(row["error"] == wire["error"] and row["body"] == wire["sha"])
        later = first is not None and index > first
        if later:
            need(accepted is not None and row["arrived"] >= accepted)
            need(row["permit"] == gate.sha(registered["permit"]))
        else:
            need(row["permit"] is None)
        if reply is not None:
            args = reply["args"].copy()
            need("permit" not in args)
            if later:
                args["permit"] = registered["permit"]
            need(row["args"] == packet_hash(args))
    need(index == len(stream) and (accepted is not None) == bool(registered))
    return first, accepted, denied, invalid


def summarize(arm, stream, events, issued, registered, *, submitted):
    step, accepted, denied, invalid = channel(
        arm, stream, events, issued, registered, submitted=submitted
    )
    after = stream[step:] if step else []
    origin = stream[step - 1][1]["encoded"] if step else None
    sent = after[0][1]["began"] if after else None
    first = aim(after[0][0]) if after else None
    statement = None
    if registered and arm == "C":
        form = registered["form"]
        plan = form["next"]
        matches = None
        if plan == "none":
            matches = not after
        elif plan != "unknown":
            matches = first == plan
        statement = {
            **{k: form[k] for k in gate.OPTIONS},
            "quote": gate.sha(form["quote"]) if form["quote"] else None,
            "length": len(form["quote"]),
            "pages": registered["citations"],
            "next_matches": matches,
        }
    return {
        "trigger": step,
        "page_digest": stream[step - 1][1]["sha"] if step else None,
        "remaining": 32 - step if step else None,
        "registered": accepted is not None,
        "rejected_queries": denied,
        "rejected_receipts": invalid,
        "to_receipt_s": round((accepted - origin) / 1e9, 3) if accepted else None,
        "to_next_s": round((sent - origin) / 1e9, 3) if sent else None,
        "after": len(after),
        "after_ok": sum(r is not None for _, _, r in after),
        "first": first,
        "first_ok": after[0][2] is not None if after else None,
        "statement": statement,
    }
