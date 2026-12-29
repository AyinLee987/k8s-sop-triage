"""R198. Read only observable server-log evidence and assistant output, never hidden reasoning."""

import json
import re
from collections import Counter
from datetime import datetime

from scripts import history_holmes as base
from triage import holmes_io as io

require = base.require
OLD = re.compile(r"Deleted pod: (cartservice-[a-z0-9-]+)")
UID = re.compile(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", re.IGNORECASE)


def visible(messages):
    """Use call IDs to pair responses. Same-batch observations are not sequential decisions."""
    batches = []
    seen = set()
    for m in messages:
        if m["role"] == "assistant":
            batches.append((m.get("content") or "", m.get("tool_calls") or [], []))
        elif m["role"] == "tool":
            require(batches)
            batches[-1][2].append(m)
    events = {}
    prose = []
    for step, (text, calls, results) in enumerate(batches, 1):
        if text.strip():
            prose.append(step)
        ids = [c["id"] for c in calls]
        require(Counter(ids) == Counter(x["tool_call_id"] for x in results))
        require(len(ids) == len(set(ids)) and not seen.intersection(ids) and all(ids))
        seen.update(ids)
        by_id = {r["tool_call_id"]: r["content"] for r in results}
        for c in calls:
            events[len(events) + 1] = (step, c["function"]["name"], by_id[c["id"]])
    require(batches and not batches[-1][1])
    return events, prose, len(batches)


def records(payload):
    marker = "tool_call_id"
    require(marker in payload)
    stream = payload[payload.find(marker) :].split("}", 1)[1]
    return [
        json.loads(line)
        for line in stream.splitlines()
        if line.startswith("{") and line.endswith("}")
    ]


def sec(row):
    return datetime.fromisoformat(row["timestamp"]).timestamp()


def orders(calls, old):
    event = calls[6][2]
    matches = re.findall(r"\{[^{}]*\}", event)
    start = [
        json.loads(x)["time"]
        for x in matches
        if old in x and '"Killing"' in x and "Stopping container server" in x
    ]
    require(len(start) == 1)
    instant = datetime.fromisoformat(start[0]).timestamp()
    raw = {i: records(calls[i][2]) for i in (50, 51, 52)}
    require([len(x) for x in raw.values()] == [9, 27, 18])
    fronts = [f for f in raw[50] if 0 < sec(f) - instant < 21]
    require(len(fronts) == 3)
    cart = [
        b
        for _, name, b in calls.values()
        if name == "fetch_pod_logs" and 'pod_name": "cartservice' in b[:220]
    ]
    require(len(cart) == 6 and not any(old in x for x in cart))
    data = []
    for f in fronts:
        require(f["http.req.path"] == "/cart/checkout" and f["http.resp.status"] == 200)
        matched = [
            r
            for r in raw[51]
            if "PlaceOrder" in r["message"]
            and f["session"] in r["message"]
            and 0 <= sec(f) - sec(r) < 0.55
        ]
        require(len(matched) == 1)
        t = sec(matched[0])
        done = [
            r
            for r in raw[52]
            if "ShipOrder] completed" in r["message"] and t <= sec(r) <= sec(f)
        ]
        sent = [
            r for r in raw[51] if "email sent" in r["message"] and t <= sec(r) <= sec(f)
        ]
        require(len(done) == len(sent) == 1)
        require(f["http.req.id"] and f["session"] and UID.fullmatch(f["session"]))
        req = any(f["http.req.id"] in b for b in cart)
        count = sum(
            1
            for b in cart
            for line in b.splitlines()
            if "EmptyCartAsync called" in line and f["session"] in line
        )
        data.append(
            [
                int(sec(f) - instant),
                round(1000 * (sec(sent[0]) - sec(done[0])), 2),
                count,
                req,
            ]
        )
    email = [
        r["timestamp"]
        for _, name, x in calls.values()
        if name == "fetch_pod_logs" and 'pod_name": "emailservice' in x[:220]
        for r in records(x)
        if "timestamp" in r
    ]
    require(email and min(email) > instant + 21)
    return {
        "order_windows": data,
        "email_rows": len(email),
        "order_steps": [calls[n][0] for n in (50, 51, 52)],
        "first_email_after_stop": int(min(email) - instant),
    }


def inspect(d, rep):
    require(io.problem(d) is None and not d["num_compactions"])
    messages = io.history(d)
    require(messages[-1]["content"].strip() == d["result"].strip())
    calls, texts, total = visible(messages)
    deletions = [(n, x) for n, (_, _, x) in calls.items() if OLD.search(x)]
    require(len(deletions) == 1)
    n, x = deletions[0]
    old = OLD.search(x)[1]
    require("Killing" in x and "SuccessfulDelete" in x)
    hits = [i for i, (_, _, s) in calls.items() if old in s]
    exit_hits = [i for i in hits if re.search(r"finishedAt|exitCode", calls[i][2])]
    result = {
        "steps": total,
        "text": texts,
        "calls": len(calls),
        "event": [calls[n][0], n],
        "old_mentions": hits,
        "exit_tokens": exit_hits,
    }
    if rep == 3:
        answer = d["result"]
        spans = []
        for anchor in [
            "cart 换版前",
            "旧 cart pod",
            "cart 还是旧版",
            "cart 仍为 rev 10",
        ]:
            require(answer.count(anchor) == 1)
            spans.append(answer.index(anchor))
        result.update(anchors=spans, **orders(calls, old))
    return result


def read(root=base.ROOT):
    return [
        inspect(io.read_response(root / f"v4-pilot-cpu2/FV07-r{r}.json"), r)
        for r in (1, 2, 3)
    ]


if __name__ == "__main__":
    print(base.first.h.encode(read()))
