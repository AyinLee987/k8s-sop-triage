"""Compare two HTTP lifetimes on a single verified frontend page. Do not join by proximity."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise

from triage import (
    frontend_events,
    grading_feedback,
    holmes_io,
    log_claim_evidence,
    log_pages,
    log_preview,
    log_time,
    request_sample,
    trajectory,
    turn_replay,
)

_FRONT = "frontend"
_START = "request started"
_END = "request complete"
_MS = 1_000_000
_ROUTES = {("POST", "/cart/checkout"): "order", ("GET", "/"): "home", ("GET", "/cart"): "cart"}


@dataclass(frozen=True, repr=False)
class _Row:
    line: int
    time: int
    event: dict


@dataclass(frozen=True, repr=False)
class _Span:
    first: _Row
    last: _Row
    kind: str

    def lines(self):
        return [self.first.line, self.last.line]


def _consistent_origin(rows):
    # Current and previous logs can share a pod name. If the application
    # exposes instance identity, require it to be uniform on the full page.
    for aliases in (
        ("pid", "process.pid"),
        ("pod_uid", "k8s.pod.uid"),
        ("container_id", "container.id"),
        ("service.instance.id",),
        ("restart_count", "k8s.container.restart_count"),
    ):
        seen = set()
        for row in rows:
            for key in aliases:
                if key not in row.event:
                    continue
                value = row.event[key]
                if aliases[0] in ("pid", "restart_count"):
                    if type(value) is not int or value < int(aliases[0] == "pid"):
                        return False
                elif type(value) is not str or not value or value.strip() != value:
                    return False
                seen.add(value)
        if len(seen) > 1 or (seen and any(not any(k in r.event for k in aliases) for r in rows)):
            return False
    return True


def _rows(body, params, shown):
    pod = params["pod_name"]
    if not body or len(body) > 1_000_000 or len(body.splitlines()) != shown:
        return None
    rows = []
    for n, text in enumerate(body.splitlines(), 1):
        text = text.removeprefix(f"{pod}/server: ")
        if text == "env platform is either empty or invalid":
            continue
        data = holmes_io.parse_object(text)
        stamp = log_time.timestamp_ns(data.get("timestamp"))
        if (
            stamp is None
            or "time" in data
            or not frontend_events.app_source(data)
            or any(data.get(k, pod) != pod for k in ("hostname", "pod", "pod_name"))
            or data.get("namespace", "boutique") != "boutique"
            or data.get("severity") not in ("debug", "info", "warning", "error")
            or data.get("level", data["severity"]) != data["severity"]
            or type(data.get("message")) is not str
        ):
            return None
        rows.append(_Row(n, stamp, data))
    return rows


def _window(rows, groups, params, footer, partial):
    # A stray start outside an absolute window may belong to an earlier
    # request. Withhold its entire identity, even if a good pair remains.
    times = [r.time for r in rows]
    if log_pages.times_fit(params, footer, min(times), max(times), require_closed=False):
        return groups, None
    bounds = log_pages._time_bounds(params, footer, False)
    if not partial or not bounds or None in bounds[:2]:
        return None, None
    start, end, _ = bounds
    allowed = log_pages.visible_times(params, footer, times)
    outside = [r for r in rows if r.time not in allowed]
    if not allowed or not outside:
        return None, None
    excluded = set()
    for row in outside:
        key = row.event.get("http.req.id")
        if type(key) is not str or key not in groups:
            return None, None
        excluded.add(key)
    selected = {key: group for key, group in groups.items() if key not in excluded}
    return selected, {
        "outside_lines": [r.line for r in outside],
        "withheld_requests": len(excluded),
        "withheld_lines": sum(len(groups[k]) for k in excluded),
        "max_excess_ns": max(max(start - r.time, r.time - end) for r in outside),
    }


def _interval(rows):
    if len(rows) < 2:
        return None
    tags = [r.event["message"] for r in rows]
    first, last = rows[0], rows[-1]
    done = request_sample.completion(last.event)
    if (
        tags[0] != _START
        or tags[-1] != _END
        or tags.count(_START) != 1
        or tags.count(_END) != 1
        or any(x.time > y.time for x, y in pairwise(rows))
        or not done
        or first.time >= last.time
        or type(last.event["http.resp.status"]) is not int
        or type(last.event["http.resp.took_ms"]) is not int
        or done.ms > 60_000
        or (last.time - first.time) // _MS != done.ms
        or first.event["severity"] != "debug"
        or last.event["severity"] != "debug"
    ):
        return None
    for row in rows:
        d = row.event
        if (d.get("http.req.method"), d.get("http.req.path"), d.get("session")) != (
            done.method,
            done.path,
            done.session,
        ):
            return None
    return _Span(first, last, _ROUTES.get((done.method, done.path), "other"))


def _group(rows):
    groups = defaultdict(list)
    for row in rows:
        req = row.event.get("http.req.id")
        if type(req) is str and req.strip() and req == req.strip():
            groups[req].append(row)
        elif row.event["message"] in (_START, _END):
            raise ValueError("missing request identifier")
    return groups


def _relation(order, home):
    shared = min(order.last.time, home.last.time) - max(order.first.time, home.first.time)
    if shared > 0:
        state = "overlap"
    elif shared == 0:
        state = "touching"
    else:
        state = "order_first" if order.last.time < home.first.time else "home_first"
    return {"order": order.lines(), "home": home.lines(), "relation": state, "distance_ns": abs(shared)}


def measure(event, params, counts, body, footer, *, partial=False):
    if event.get("service") != _FRONT or params.get("namespace") != "boutique":
        return None
    try:
        rows = _rows(body, params, counts[1])
        if not rows or not _consistent_origin(rows):
            return None
        groups, skipped = _window(rows, _group(rows), params, footer, partial)
        if groups is None:
            return None
    except (ValueError, RecursionError, OverflowError):
        return None
    spans = [span for group in groups.values() if (span := _interval(group))]
    if skipped and not spans:
        return None
    orders = [s for s in spans if s.kind == "order"]
    homes = [s for s in spans if s.kind == "home"]
    if len(orders) * len(homes) > 4096:
        return None
    reversed_steps = [a.time - b.time for a, b in pairwise(rows) if a.time > b.time]
    return {
        "call": event["call"],
        "visible_from": event["visible_from"],
        "shown": counts[1],
        "omitted": counts[3],
        "backsteps": len(reversed_steps),
        "max_backstep_ns": max(reversed_steps, default=0),
        "reversed_requests": sum(any(a.time > b.time for a, b in pairwise(group)) for group in groups.values()),
        "intervals": len(spans),
        "route_counts": dict(Counter(s.kind for s in spans)),
        "pairs": [_relation(o, h) for o in orders for h in homes],
        **({"partial": skipped} if skipped else {}),
    }


def inspect(raw, *, partial=False):
    if grading_feedback.FIELDS.intersection(raw):
        raise ValueError("unsupported feedback")
    trace = trajectory.review(raw)
    if trace["state"] not in {"review", "no_flags"}:
        return {"state": "abstain", "verified": 0, "pages": []}
    if not turn_replay.project(raw, trace)["available"]:
        raise ValueError("cannot verify frontend trace")
    history = holmes_io.evidence_history(raw)
    if any(m["role"] != "assistant" and m.get("tool_calls") not in (None, []) for m in history):
        raise ValueError("tool request outside assistant turn")
    requests = {q["id"]: q for m in history if m["role"] == "assistant" for q in m.get("tool_calls") or ()}
    replies = {m["tool_call_id"]: m for m in history if m["role"] == "tool"}
    verified = log_claim_evidence._pages(raw, trace, {_FRONT}, requests, replies)
    pages = []
    for event, params, counts in verified:
        data = raw["tool_calls"][event["call"] - 1]["result"]["data"]
        body, footer = log_preview.split_output(data.replace("\r\n", "\n").lstrip("\n"))
        if footer and (page := measure(event, params, counts, body, footer, partial=partial)):
            pages.append(page)
    return {"state": "checked", "verified": len(verified), "pages": pages}


def note(raw, currency):
    """Private comparison table. Do not turn a pair of observations into an error finding."""
    try:
        result = inspect(raw)
    except ValueError:
        # A compacted history or ambiguous request cannot support a note.
        return None
    comparisons = []
    for page in result["pages"]:
        for pair in page["pairs"]:
            selected = bool(
                currency
                and page["call"] == currency["frontend"]["call"]
                and pair["order"] == [currency["order_lines"][i] for i in (0, -1)]
                and pair["home"] == [currency["home_lines"][i] for i in (0, -1)]
            )
            comparisons.append(
                {
                    "call": page["call"],
                    "visible_from": page["visible_from"],
                    "omitted": page["omitted"],
                    **pair,
                    "currency_example": selected,
                }
            )
    if not comparisons:
        return None
    return {"pairs": comparisons}


def markdown(data):
    labels = {
        "order_first": "下单先结束",
        "home_first": "首页先结束",
        "touching": "边界相同",
        "overlap": "重叠",
    }
    lines = [
        "## 同一前端的下单与首页时间对照",
        "",
        "每行取自同一回包，行号按可见正文计。时间一栏为间隔或重叠长度。省略行不参与判断。",
        "",
        "| 回包 | 首次可见轮 | 省略行 | 下单行 | 首页行 | 关系 | 毫秒 |",
        "|---|---:|---:|---|---|---|---:|",
    ]
    for row in data["pairs"]:
        order = "–".join(map(str, row["order"]))
        home = "–".join(map(str, row["home"]))
        star = "（引文对照）" if row["currency_example"] else ""
        digits = 6 if 0 < row["distance_ns"] < 1000 else 3
        lines.append(
            f"| #{row['call']} | {row['visible_from']} | {row['omitted']} | {order} | {home} | "
            f"{labels[row['relation']]}{star} | {row['distance_ns'] / 1e6:.{digits}f} |"
        )
    if any(r["currency_example"] for r in data["pairs"]):
        lines.extend(
            ["", "引文对照选用报告所举首页和下单。共同等待的说法未指明首页，无法排除其他未展示的并发请求。"]
        )
    lines.extend(["", "时间重叠不能说明两笔请求都在等同一服务。每对记录只说明所列两笔的关系。", ""])
    return "\n".join(lines)
