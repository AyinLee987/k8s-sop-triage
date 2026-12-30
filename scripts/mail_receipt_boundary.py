"""R293. Audit visible mail timestamps. Identity and elapsed RPC time remain unknown.

The private projection contains all same-page occurrences and all repeat reads.
The public view has only report-relative seconds for r3, fractional digit
counts, signed deltas, anonymous source positions and terminal answer anchors.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from scripts import harness_session as h
from scripts import history_rollout as hist
from triage import clock_evidence as clock
from triage import holmes_io as io
from triage import trajectory
from triage.log_time import NS, STAMP

need = hist.require
DOC = Path(__file__).resolve().parents[1] / "docs" / "MAIL_RECEIPT_BOUNDARY.json"
DIGEST = "98a24efcfd2a758f964feeb6590c77d0a2981375c8963478067d4071c7ae3ee3"
MARKERS = {
    "sent": "order confirmation email sent to ",
    "received": "A request to send order confirmation email to ",
    "clear": "EmptyCartAsync called with userId=",
}
TYPES = {"checkoutservice": "sent", "emailservice": "received", "cartservice": "clear"}
DAY = 86400
END = 6 * 3600 + 30 * 60 + 20
CLAIM = (-47, -33, -22, -16, -2, 0)
ANCHORS = (
    "同一订单用 email 地址串起来",
    "| ShipOrder→emailservice",
    "| email RPC 本身",
    "06:29:33、06:29:47、06:29:58、06:30:04、06:30:18、06:30:20",
    "该分段内",
    "emailservice 处理 0.4ms",
)


def parse(line, pod, service):
    """Keep both time stamps at their printed precision. Validate the server log schema."""
    k = TYPES[service]
    event = clock._event(line, pod, service)
    need(k != "clear" and event is not None)
    ns, label = event
    row = io.parse_object(line)
    msg = row["message"]
    need(
        set(row)
        == {"timestamp", "message", "severity"}
        | ({"taskName", "name"} if k == "received" else set())
    )
    if k == "sent":
        need(label == "sent")
        m = re.fullmatch(re.escape(MARKERS[k]) + r'"([^"\s]+)"', msg)
        digits = len(re.fullmatch(STAMP, row["timestamp"])[2] or "")
    else:
        m = re.fullmatch(re.escape(MARKERS[k]) + r"(\S+) has been received\.", msg)
        stamp = json.loads(line, parse_float=Decimal)["timestamp"]
        need(isinstance(stamp, Decimal))
        digits = -stamp.as_tuple().exponent
    need(m and "@" in m[1] and 0 <= digits <= 9)
    return m[1], ns, digits


def track(pool, page, pod, line, parsed, pos):
    """Treat a repeated page as a reread, never merge two copies inside a page."""
    page[pod, line] += 1
    identity = pod, line, page[pod, line]
    row = pool.setdefault(identity, (*parsed, []))
    need(row[:3] == parsed)
    row[-1].append(pos)


def extract(raw):
    msgs = io.history(raw)
    need(msgs == io.evidence_history(raw) and msgs[-1]["content"] == raw["result"])
    io.completed_tools(msgs)
    calls, texts, turns = hist.visible(msgs)
    params = {}
    events = trajectory.observation_events(raw, log_args=params)
    order = clock._issued(raw)
    need(set(order.values()) == set(calls) and len(order) == len(calls) == len(events))
    expected = Counter()
    for j, (_, _, body) in calls.items():
        for k, m in MARKERS.items():
            expected[j, k] = body.count(m)
        # The absence of these additional tokens is a check specific to this archive.
        need(
            not re.search(
                r"(?i)SendOrderConfirmation|traceparent|trace_id|clock_offset|ntp_offset",
                body,
            )
        )
    found = Counter()
    pool = {"sent": {}, "received": {}}
    clear = []
    for e, rows, _, _, _ in clock._pages(raw, events, params):
        service = e["service"]
        if service not in TYPES:
            continue
        k = TYPES[service]
        j = order[e["call"]]
        st, name, _ = calls[j]
        need(
            st == e["turn"] and st + 1 == e["visible_from"] and name == "fetch_pod_logs"
        )
        pod = params[e["call"]]["pod_name"]
        seen = Counter()
        for n, line in rows:
            pos = [j, n, st + 1]
            if k == "clear":
                if "emptycart" in line.lower():
                    need(re.fullmatch(re.escape(MARKERS[k]) + r"[a-z0-9-]+", line))
                    clear.append(pos)
                    found[j, k] += 1
                continue
            if MARKERS[k] not in line:
                need(
                    k == "sent"
                    and clock._event(line, pod, service)[1] in ("place_order", "paid")
                )
                continue
            found[j, k] += 1
            track(pool[k], seen, pod, line, parse(line, pod, service), pos)
    need(found == expected)
    return pool, sorted(clear), texts, turns


def project(pool, timed):
    groups = defaultdict(lambda: {"sent": [], "received": []})
    days = set()
    for k, data in pool.items():
        for recipient, ns, digits, src in data.values():
            days.add(ns // NS // DAY)
            groups[recipient][k].append(
                (
                    ns,
                    {
                        "digits": digits,
                        "at": sorted(src),
                        "sec": ns // NS % DAY - END if timed else None,
                    },
                )
            )
    need(not timed or len(days) == 1)
    result = []
    for row in groups.values():
        item = {k: [obs for _, obs in vals] for k, vals in row.items()}
        a, b = row["sent"], row["received"]
        item["delta_ns"] = a[0][0] - b[0][0] if len(a) == len(b) == 1 else None
        result.append(item)
    return result


def anchors(text):
    need("06:30:26 之后 16 单" in text)
    out = []
    for token in ANCHORS:
        need(text.count(token) == 1)
        a = text.index(token)
        start = text.rfind("\n", 0, a) + 1
        end = text.find("\n", a)
        need(end > a and not any(x[0] == start for x in out))
        out.append([start, end, h.digest(text[start:end])])
    return out


def report(raw, i):
    prev = hist.inspect(raw, i)
    pool, clear, texts, turns = extract(raw)
    need(texts == [1, turns] and prev["steps"] == turns)
    ans = raw["result"]
    return {
        "turn": turns,
        "sha": h.digest(ans),
        "length": len(ans),
        "spans": anchors(ans) if i == 3 else [],
        "clear_reads": clear,
        "groups": project(pool, i == 3),
    }


def band(second):
    return "early" if second <= 0 else "late" if second >= 6 else "gap"


def stats(xs):
    if not xs:
        return {"n": 0}
    xs = sorted(xs)
    n = len(xs)
    return {
        "n": n,
        "min_ns": xs[0],
        "median_twice_ns": xs[(n - 1) // 2] + xs[n // 2],
        "max_ns": xs[-1],
        "negative": sum(v < 0 for v in xs),
        "rounds_to_0_4": sum(350000 <= v < 450000 for v in xs),
    }


def summarize(report, timed):
    loc = set()
    pages = {}

    def verify(pos):
        call, line, visible = pos
        need(
            all(type(x) is int and x > 0 for x in pos) and 1 < visible <= report["turn"]
        )
        need((call, line) not in loc and pages.setdefault(call, visible) == visible)
        loc.add((call, line))

    for pos in report["clear_reads"]:
        verify(pos)
    counts = Counter()
    times = {k: Counter() for k in ("sent", "received")}
    digits = {k: Counter() for k in times}
    values = []
    turns = defaultdict(list)
    windows = {name: [] for name in ("early", "gap", "late")}
    for item in report["groups"]:
        a, b, d = item["sent"], item["received"], item["delta_ns"]
        need(a or b)
        for k, seconds in times.items():
            for obs in item[k]:
                refs = obs["at"]
                need(
                    refs
                    and refs == sorted(refs)
                    and len({p[0] for p in refs}) == len(refs)
                )
                for pos in refs:
                    verify(pos)
                counts[k] += 1
                counts[k + "_reread"] += len(refs) - 1
                v = obs["digits"]
                need(type(v) is int and 0 <= v <= 9)
                digits[k][str(v)] += 1
                if timed:
                    need(type(obs["sec"]) is int and -END <= obs["sec"] < DAY - END)
                    seconds[obs["sec"]] += 1
                else:
                    need(obs["sec"] is None)
        if len(a) != 1 or len(b) != 1:
            need(d is None)
            counts[
                "multiple"
                if max(len(a), len(b)) > 1
                else "sent_only"
                if a
                else "received_only"
            ] += 1
            continue
        need(
            type(d) is int and d % 10 ** (9 - max(a[0]["digits"], b[0]["digits"])) == 0
        )
        if timed:
            need(abs(d - (a[0]["sec"] - b[0]["sec"]) * NS) < NS)
            windows[band(a[0]["sec"])].append(d)
        step = max(min(p[2] for p in obs["at"]) for obs in (a[0], b[0]))
        turns[str(step)].append(d)
        values.append(d)
    out = {
        "counts": {
            k: counts[k]
            for k in (
                "sent",
                "received",
                "sent_reread",
                "received_reread",
                "sent_only",
                "received_only",
                "multiple",
            )
        },
        "clear_reads": len(report["clear_reads"]),
        "digits": {k: dict(v) for k, v in digits.items()},
        "all": stats(values),
        "visible": {k: stats(v) for k, v in turns.items()},
    }
    if timed:
        out["windows"] = {k: stats(v) for k, v in windows.items()}
        out["markers"] = {
            k: {w: sum(c for s, c in v.items() if band(s) == w) for w in windows}
            for k, v in times.items()
        }
        out["claimed_seconds"] = {k: [v[s] for s in CLAIM] for k, v in times.items()}
        out["first_receipt_sec"] = min(times["received"])
    return out


def derive(reports):
    need(len(reports) == 3)
    for i, r in enumerate(reports, 1):
        need(len(r["spans"]) == (len(ANCHORS) if i == 3 else 0))
        last = 0
        for a, b, sha in r["spans"]:
            need(last <= a < b <= r["length"] and re.fullmatch("[0-9a-f]{64}", sha))
            last = b
    return [summarize(r, i == 3) for i, r in enumerate(reports, 1)]


def recover(root=hist.base.ROOT):
    reports = [
        report(io.read_response(root / "v4-pilot-cpu2" / f"FV07-r{i}.json"), i)
        for i in (1, 2, 3)
    ]
    return {"reports": reports, "summary": derive(reports)}


def check():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["summary"] == derive(d["reports"]))
    return d


if __name__ == "__main__":
    print(h.encode(check()["summary"]))
