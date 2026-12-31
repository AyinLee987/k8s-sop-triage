"""R344. Rebuild two observable prefixes from one archived, read-only investigation."""

import re

from scripts import harness_session as h
from scripts import history_holmes, monitor_review_text
from scripts import pilot_tool_receipts as receipt
from scripts import upstream_scan as source
from triage import boutique, trajectory
from triage.redecision import require

NAMES = sorted(boutique.SERVICES)
OMIT = {"TodoWrite", "fetch_skill"}
TICKET = re.compile(r"用户反馈：(.+?)\n监控看到的用户侧情况：(.+?)\n\n", re.DOTALL)
LIMIT = 1600
IDENT = re.compile(
    r"(?i)https?://[^\s,;'\"\\]*|\bsop-[a-z0-9_.-]+|(?:[a-z0-9._+-]+)@[a-z0-9_.-]+|"
    r"(?<!\d)\d{1,3}(?:\.\d{1,3}){3}(?!\d)|"
    r"(?<![a-f0-9])[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}(?![a-f0-9])|"
    r"\b[a-z0-9_+/=-]{48,}\b",
    re.ASCII,
)
PRIVATE = re.compile(
    r"(?i)password|private key|client_secret|access_token|authorization|bearer\s+|credit.?card|street.?address|cookie\s*[:=]"
)
LEAK = re.compile(
    r"(?i)\bF[TLV]\d{2}\b|sop-(lab|copy)|grades_final|ground.?truth|root_causes|inject(?:ed|ion|_time)|scenario[_-]?id|[a-z0-9]@|https?://"
)


def clean(text, aliases):
    def mask(m):
        return aliases.setdefault(m[0], f"[ID{len(aliases) + 1}]")

    text = "\n".join(
        "〔省略敏感字段行〕" if PRIVATE.search(line) else line
        for line in text.splitlines()
    )
    text = monitor_review_text.MASK.sub(mask, text)
    text = IDENT.sub(mask, text)
    h.safe(text)
    require(not LEAK.search(text))
    return text


def shorten(text):
    if len(text) <= LIMIT:
        return [text]
    return [text[: LIMIT // 2], text[-LIMIT // 2 :]]


def ticket(raw, history):
    question = raw["prompt"]
    [(symptom, summary)] = TICKET.findall(question)
    users = [x["content"] for x in history if x["role"] == "user"]
    require(len(users) == 1 and users[0].startswith(question))
    [stamp] = history_holmes.CLOCK.findall(users[0][len(question) :])
    return {"用户反馈": symptom, "监控": summary, "原始查询时钟UTC秒": int(stamp)}


def check_batches(history):
    """The issue turn can stand for a complete batch only after every reply arrived."""
    pending = set()
    for msg in history:
        if msg["role"] == "assistant":
            require(not pending)
            calls = msg.get("tool_calls") or []
            pending = {call["id"] for call in calls}
            require(len(pending) == len(calls))
        elif msg["role"] == "tool":
            cid = msg["tool_call_id"]
            require(cid in pending)
            pending.remove(cid)
    require(not pending)


def pages(raw):
    history = source.source.seal.messages(raw)
    check_batches(history)
    rows = receipt.audit(history, raw["tool_calls"])
    by_id = {c["tool_call_id"]: c for c in raw["tool_calls"]}
    calls = [
        c
        for msg in history
        if msg["role"] == "assistant"
        for c in msg.get("tool_calls") or []
    ]
    book = {}
    intro = {
        k: clean(v, book) if isinstance(v, str) else v
        for k, v in ticket(raw, history).items()
    }
    data = []
    for row, req in zip(rows, calls, strict=True):
        call = by_id[req["id"]]
        name = call["tool_name"]
        if name in OMIT:
            continue
        result = call["result"]
        require(name in trajectory.TOOLS)
        data.append(
            {
                "批": row["turn"],
                "号": row["issued"],
                "工具": name,
                "参数": clean(h.encode(result["params"]), book),
                "状态": row["outcome"],
                "回包": shorten(clean(result["data"], book))
                if row["outcome"] == "returned"
                else [],
            }
        )
    stop = rows[-1]["turn"]
    cut = min(8, stop - 1)
    require(cut >= 1 and len(data) > 0)
    early = [p for p in data if p["批"] <= cut]
    return intro, early, data, cut, stop


def choices(pages):
    return [
        v["号"]
        for v in pages
        if v["状态"] == "returned" and any(p.strip() for p in v["回包"])
    ]


def collect():
    papers = {}
    audit = {}
    frozen = source.verified()
    for _, items in source.source.inputs():
        for key, raw in items:
            intro, early, full, cut, stop = pages(raw)
            require(key not in papers and stop == frozen[key]["last"] - 1)
            require(early == full[: len(early)] and early and len(full) > len(early))
            papers[key] = {"工单": intro, "early": early, "full": full}
            audit[key] = {
                "cut": cut,
                "stop": stop,
                "seen": sorted(trajectory.services(h.encode([intro, early]))),
                "ticket": h.digest(intro),
                **{
                    mode: {
                        "digest": h.digest(part),
                        "usable": choices(part),
                        "size": len(part),
                        "abridged": sum(len(x["回包"]) == 2 for x in part),
                    }
                    for mode, part in [("early", early), ("full", full)]
                },
            }
    require(papers.keys() == frozen.keys())
    return papers, dict(sorted(audit.items()))
