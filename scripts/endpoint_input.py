"""R351. Reconcile raw returns and the exact R344 receipts before consulting service labels."""

from collections import Counter

from scripts import endpoint_events as event
from scripts import endpoint_logs as log
from scripts import quota_signal_input as source
from scripts import relay_sessions as session
from triage.log_time import NS, timestamp_ns

inp, h, need = session.inp, session.h, session.need
DOC = session.DOC.with_name("ENDPOINT_PAGES.json")
DIGEST = "13636886de78765d0d5964c77900528a826453b7f84972aae0bbf1c0a8cb3727"


def compact(hits, record):
    """Keep multiplicity for the page audit only. Never score by counting lines."""
    keys = (
        ("service", "kind", "age", "visible")
        if record == "events"
        else ("kind", "target", "via", "age", "visible")
    )
    counts = Counter(tuple(r[key] for key in keys) for r in hits)
    return [dict(zip(keys, key, strict=True), count=v) for key, v in counts.items()]


def capture(raw, meta):
    intro, early, full, cut, stop = inp.pages(raw)
    need(
        (cut, stop) == (meta["cut"], meta["stop"]) and h.digest(intro) == meta["ticket"]
    )
    need(
        h.digest(early) == meta["early"]["digest"]
        and h.digest(full) == meta["full"]["digest"]
    )
    history = inp.source.source.seal.messages(raw)
    calls = [
        req
        for m in history
        if m["role"] == "assistant"
        for req in m.get("tool_calls") or []
    ]
    saved = {x["tool_call_id"]: x for x in raw["tool_calls"]}
    book = {}
    for text in inp.ticket(raw, history).values():
        if isinstance(text, str):
            inp.clean(text, book)
    clock = intro["原始查询时钟UTC秒"]
    start = timestamp_ns(raw["before"]["since"])
    need(start is not None and start % NS == 0 and start < clock * NS)
    pages = []
    for item in full:
        issued = item["号"]
        call = saved[calls[issued - 1]["id"]]
        tool = call["tool_name"]
        result = call["result"]
        params = result["params"]
        need(item["工具"] == tool and item["参数"] == inp.clean(h.encode(params), book))
        state = item["状态"]
        if state == "returned":
            raw_body = result["data"]
            body = inp.clean(raw_body, book)
            need(inp.shorten(body) == item["回包"])
        if tool == "fetch_pod_logs":
            kind = "logs"
        elif tool.startswith("kubernetes_") and params.get("kind", "").lower() in (
            "events",
            "event",
            "events.events.k8s.io",
        ):
            kind = "events"
        else:
            need("event" not in params.get("kind", "").lower())
            continue
        page = {"turn": item["批"], "issued": issued, "type": kind, "state": state}
        if kind == "logs":
            owner = log.owner(params)
            if owner:
                need(owner in item["参数"])
            page["source"] = owner
        if state == "returned":
            if kind == "logs":
                data = log.page(params, raw_body, body, book.copy(), start // NS, clock)
            else:
                need(params.get("namespace") == "boutique")
                data = event.events(
                    raw_body,
                    body,
                    book.copy(),
                    clock,
                    start // NS,
                    query=params.get("jq_expr"),
                )
            data["hits"] = compact(data["hits"], kind)
            page.update(data, short=len(item["回包"]) > 1)
        pages.append(page)
    return {
        "cut": cut,
        "stop": stop,
        "requests": len(full),
        "successful": sum(i["状态"] == "returned" for i in full),
        "pages": pages,
    }


def collect():
    meta = session.verified()["pages"]
    cases = {}
    for _, group in source.priority.inputs():
        for k, raw in group:
            need(k not in cases)
            cases[k] = capture(raw, meta[k])
    need(cases.keys() == meta.keys())
    return {"plan": session.DIGEST, "records": dict(sorted(cases.items()))}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["plan"] == session.DIGEST)
    return data["records"]


if __name__ == "__main__":
    need(h.digest(collect()) == DIGEST)
    print(DIGEST)
