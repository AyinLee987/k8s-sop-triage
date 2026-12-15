"""Controlled statements over a fixed, redacted projection of historical FL tool pages.

Only a small set of typed observations may leave this module. There are no
original request/session IDs, URLs, timestamps, model messages, grades or errors
in a reviewer task. Use a fresh local ID space per investigation.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

from scripts.trajectory_cost import DEFAULT, sources
from triage import visible_failures
from triage.holmes_io import parse_object, read_response
from triage.log_pages import validated_pages
from triage.request_sample import completion
from triage.trajectory import observation_events, review

BATCHES = {
    "FL02-r1": (6, 38, 42),
    "FL04-r3": (6,),
    "FL05-r3": (6,),
    "FL06-r2": (8, 25, 27, 28, 29),
}
_ROUTES = {
    ("POST", "/cart/checkout"): "checkout",
    ("GET", "/"): "home",
    ("GET", "/cart"): "cart",
    ("POST", "/cart"): "add",
}
FIELDS = ["line", "request", "session", "route", "type", "status", "ms"]


def _route(done):
    if done.method == "GET" and re.fullmatch("/product/[A-Z0-9]{10}", done.path):
        return "product"
    return _ROUTES.get((done.method, done.path))


def _local(book, key):
    return book.setdefault(key, len(book) + 1)


def _positions(body, pod):
    positions = {}
    for line_number, line in enumerate(body.splitlines(), 1):
        try:
            row = parse_object(line.removeprefix(f"{pod}/server: "))
        except (ValueError, RecursionError):
            continue
        req, kind = row.get("http.req.id"), row.get("message")
        if isinstance(req, str) and kind in ("request complete", "request error"):
            positions.setdefault((req, kind), line_number)
    return positions


def project(raw, calls):
    """Retain the original line number and equality relationships, even across pages."""
    args = {}
    trace = review(raw)
    events = observation_events(raw, log_args=args)
    if not events or trace["state"] not in ("review", "no_flags"):
        raise ValueError("expected a complete investigation")
    check = {r["call"]: r for r in visible_failures.page_facts(raw, trace)}
    pages = {}
    facts, identities, conflicts = {}, {}, set()
    for event, body, _, counts in validated_pages(raw, events, args, ("frontend",)):
        call = event["call"]
        pod = args[call]["pod_name"]
        # A contradictory record elsewhere is still relevant to the same identifier.
        page = visible_failures._collect(body, pod, event["target"], identities, facts, conflicts)
        if call in calls:
            pages[call] = (counts[1], page, _positions(body, pod))
    if set(pages) != set(calls) or not set(pages) <= check.keys():
        raise ValueError("missing or inconsistent source page")
    requests, sessions = {}, {}
    output = []
    for page_no, call in enumerate(calls):
        shown, page, positions = pages[call]
        lines = []
        for req, kinds in page.items():
            if req in conflicts or "request complete" not in kinds:
                continue
            done = completion(facts[req, "request complete"])
            if not done or not (route := _route(done)):
                continue
            if not done.ms.is_integer():
                raise ValueError("would lose duration precision")
            keys = [_local(requests, req), _local(sessions, done.session), route]
            line = positions[req, "request complete"]
            lines.append([line, *keys, "C", done.status, int(done.ms)])
            if (
                "request error" in kinds
                and done.status >= 500
                and visible_failures._paired(facts[req, "request error"], done)
            ):
                lines.append([positions[req, "request error"], *keys, "E", None, None])
        ref = check[call]
        if (
            sum(r[4] == "C" for r in lines) != ref["usable"]
            or sum(r[4] == "E" for r in lines) != ref["paired_errors"]
            or sum(r[5] == 500 for r in lines) != ref["http_500"]
        ):
            raise ValueError("projection and evidence disagree")
        output.append({"page": chr(65 + page_no), "shown": shown, "rows": sorted(lines)})
    return output


def load():
    result = {}
    for name, calls in BATCHES.items():
        (path,) = sources(DEFAULT / (name + ".json"))
        result[name] = project(read_response(path), calls)
    return result


def _test(text, route, code, *, lo=0, hi=None, pages="", at_least=1, session=False, paired=False):
    return {
        "text": text,
        "route": route,
        "code": code,
        "lo": lo,
        "hi": hi,
        "pages": pages,
        "at_least": at_least,
        "session": session,
        "paired": paired,
    }


def _statements():
    q = _test
    return {
        "FL02-r1": [
            q("B 页的购物车查看，200 响应都在 500ms 以内，含 500。", "cart", 200, lo=501, pages="B"),
            q("A 页上不曾有商品详情 200 响应达到 500ms。", "product", 200, lo=500, pages="A"),
            q("打开首页拿到 200 的请求，B 页没有任何一笔耗时低于 318ms。", "home", 200, hi=317, pages="B"),
            q("成功下单返回 200 的请求在同一会话最多出现一次。", "checkout", 200, at_least=2, session=True),
            q(
                "C 页中没有耗时达到 20 秒并有同页错误记录的商品详情 500。",
                "product",
                500,
                lo=20000,
                pages="C",
                paired=True,
            ),
            q("首页的 500 都慢于 15 秒。", "home", 500, hi=15000),
            q(
                "B 页加购返回 302 的请求，严格超过 700ms 的不到两笔。",
                "add",
                302,
                lo=701,
                pages="B",
                at_least=2,
            ),
            q("A 页加购返回 302 的耗时都不超过 620ms。", "add", 302, lo=621, pages="A"),
            q(
                "跨 A、B 两页合计，下单 200 同时耗时达到 850ms 的独立请求最多六笔。",
                "checkout",
                200,
                lo=850,
                pages="AB",
                at_least=7,
            ),
            q(
                "C 页同一会话内，商品详情返回 500 的独立请求不超过一笔。",
                "product",
                500,
                pages="C",
                at_least=2,
                session=True,
            ),
        ],
        "FL04-r3": [
            q("这批加购 302 没有一笔低于 180ms。", "add", 302, hi=179),
            q("这批加购 302 每笔都小于 300ms。", "add", 302, lo=300),
            q("没有哪个会话拿到过三笔不同的加购 302。", "add", 302, at_least=3, session=True),
            q("超过两秒的 200 响应没有发生在下单。", "checkout", 200, lo=2001),
            q("成功下单的 200 响应没有达到 2100ms。", "checkout", 200, lo=2100),
            q("查看购物车的 200 都在 1600ms 以上，含边界。", "cart", 200, hi=1599),
            q("拉商品详情返回 200，没有会话能找到四笔不同的请求。", "product", 200, at_least=4, session=True),
            q("同一会话成功下单返回 200 的情况，没有出现两笔。", "checkout", 200, at_least=2, session=True),
            q("查看购物车 200，超过 2200ms 的请求至多三笔。", "cart", 200, lo=2201, at_least=4),
            q("首页返回 200 的请求中，没有哪个耗时刚好 300ms。", "home", 200, lo=300, hi=300),
        ],
        "FL05-r3": [
            q("下单 500 中没有耗时达到 180ms 的请求。", "checkout", 500, lo=180),
            q("同一会话出现过的下单 500 都不足八个不同请求。", "checkout", 500, at_least=8, session=True),
            q(
                "下单返回 500、耗时超过 24ms 而且同页有对应错误行的，最多一笔。",
                "checkout",
                500,
                lo=25,
                paired=True,
                at_least=2,
            ),
            q(
                "同一会话内，下单返回 500 的耗时达到 24ms 的请求不到两笔。",
                "checkout",
                500,
                lo=24,
                at_least=2,
                session=True,
            ),
            q("下单 500 的耗时严格大于 47ms 的独立请求，不到两笔。", "checkout", 500, lo=48, at_least=2),
            q("加购返回 302，耗时都不到 2ms。", "add", 302, lo=2),
            q(
                "返回 500 且同页有对应错误记录的下单请求，没有一笔短于 9ms。",
                "checkout",
                500,
                hi=8,
                paired=True,
            ),
            q("商品详情返回 200 的访问都是 10ms 以内。", "product", 200, lo=11),
            q("下单返回 500，刚好 12ms 的独立请求至多一笔。", "checkout", 500, lo=12, hi=12, at_least=2),
            q("下单没有拿到过 503 响应。", "checkout", 503),
        ],
        "FL06-r2": [
            q("单看 D、E 两页，查看购物车返回 500 的独立请求至多三笔。", "cart", 500, pages="DE", at_least=4),
            q(
                "单看 D、E 两页，查看购物车 500 且耗时恰好 5ms 的独立请求不到两笔。",
                "cart",
                500,
                lo=5,
                hi=5,
                pages="DE",
                at_least=2,
            ),
            q(
                "A 页下单返回 500 的记录，没有任何一笔同时能对上同页的错误行。",
                "checkout",
                500,
                pages="A",
                paired=True,
            ),
            q("C 页里没有拿到 500 而且同页能对到错误行的下单请求。", "checkout", 500, pages="C", paired=True),
            q(
                "A 页有对应错误行的查看购物车 500，在单一会话里最多一笔独立请求。",
                "cart",
                500,
                pages="A",
                at_least=2,
                paired=True,
                session=True,
            ),
            q("单看 B、D、E 三页，查看购物车 500 去重后不满六笔。", "cart", 500, pages="BDE", at_least=6),
            q("C 页下单返回 500 的请求，耗时都不到 10ms。", "checkout", 500, pages="C", lo=10),
            q("B 页的查看购物车 500，耗时都超过 3ms。", "cart", 500, pages="B", hi=3),
            q("所有页面中每个会话的下单 500 不超过一笔独立请求。", "checkout", 500, at_least=2, session=True),
            q("跨页查看购物车 500，达到四笔不同请求的会话不存在。", "cart", 500, at_least=4, session=True),
        ],
    }


def _ticket(key, query):
    return sha256((key + "|" + query["text"]).encode()).hexdigest()[:6]


def prepare(data):
    tasks = {}
    labels = {}
    for i, (name, statements) in enumerate(_statements().items(), 1):
        key = f"panel{i}"
        questions = {_ticket(key, query): query["text"] for query in statements}
        if len(questions) != len(statements) or set(questions) & labels.keys():
            raise ValueError("duplicate ticket")
        labels.update({_ticket(key, query): (key, query) for query in statements})
        table = [",".join(FIELDS)]
        for page in data[name]:
            for line, *values in page["rows"]:
                table.append(
                    ",".join([page["page"] + str(line), *("" if v is None else str(v) for v in values)])
                )
        tasks[key] = {"observations": table, "questions": dict(sorted(questions.items()))}
    return tasks, labels


def _matching(query, rows):
    """Group eligible completions by request, never by the number of lines."""
    errors = {(ref[0], req) for ref, (req, _, _, kind, _, _) in rows.items() if kind == "E"}
    groups = defaultdict(set)
    for ref, (req, session, route, kind, status, ms) in rows.items():
        if kind != "C" or route != query["route"] or status != query["code"]:
            continue
        if query["pages"] and ref[0] not in query["pages"]:
            continue
        if ms < query["lo"] or (query["hi"] is not None and ms > query["hi"]):
            continue
        if query["paired"] and (ref[0], req) not in errors:
            continue
        groups[session if query["session"] else None].add(req)
    return max((len(ids) for ids in groups.values()), default=0)


def _index(data):
    return {
        f"panel{i}": {page["page"] + str(num): tuple(row) for page in data[name] for num, *row in page["rows"]}
        for i, name in enumerate(BATCHES, 1)
    }


def evaluate(data, answers):
    tasks, labels = prepare(data)
    if not isinstance(answers, dict) or set(answers) != set(labels):
        raise ValueError("wrong ticket set")
    indexed = _index(data)
    details = {}
    for ticket, (panel, query) in labels.items():
        refs = answers[ticket]
        rows = indexed[panel]
        if not isinstance(refs, list) or not all(isinstance(x, str) for x in refs):
            raise ValueError("expected lists of line references")
        observed = _matching(query, rows)
        expected = observed >= query["at_least"]
        minimal = query["at_least"] * (2 if query["paired"] else 1) if expected else 0
        if not refs:
            verdict = "miss" if expected else "control"
        elif not expected:
            verdict = "false_alarm"
        elif set(refs) - rows.keys():
            verdict = "unknown_line"
        elif _matching(query, {k: rows[k] for k in refs}) < query["at_least"]:
            verdict = "insufficient"
        elif len(refs) != minimal:
            verdict = "redundant"
        else:
            verdict = "minimal"
        details[ticket] = {
            "panel": panel,
            "matched": observed,
            "required": query["at_least"],
            "needed_lines": minimal,
            "cited": len(refs),
            "result": verdict,
        }
    summary = Counter(d["result"] for d in details.values())
    positive = sum(d["needed_lines"] > 0 for d in details.values())
    return {
        "cases": len(labels),
        "positive": positive,
        "negative": len(labels) - positive,
        "detected": positive - summary["miss"],
        "correct_minimal": summary["minimal"],
        "false_alarms": summary["false_alarm"],
        "counts": dict(summary),
        "panel_sha256": sha256(json.dumps(tasks, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        "details": details,
    }


def replay():
    data = load()
    path = Path(__file__).resolve().parents[2] / "tests/fixtures/history_citations.json"
    stored = read_response(path)
    readers = stored["answers"]
    results = {name: evaluate(data, answers) for name, answers in readers.items()}
    if set(readers) != {"read", "code"} or any(
        r["panel_sha256"] != stored["panel_sha256"] for r in results.values()
    ):
        raise ValueError("saved citations belong to different evidence")
    return results


if __name__ == "__main__":
    print(
        json.dumps(
            {k: {n: v for n, v in value.items() if n != "details"} for k, value in replay().items()}, indent=2
        )
    )
