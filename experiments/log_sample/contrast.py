"""Minimal evidence pairs for a local frontend log reviewer.

Change one field in one displayed row. The report and distractors stay fixed.
Two blind readers each receive one side, without labels or the counterpart.
No customer data, prompts from live runs, API calls or dataset downloads.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from triage.holmes_io import read_response

HERE = Path(__file__).resolve().parents[2] / "tests" / "fixtures"


def _done(req, status, path="/", method="GET", ms=37):
    return {
        "request": req,
        "message": "request complete",
        "status": status,
        "path": path,
        "method": method,
        "ms": ms,
    }


def _error(req, severity="error"):
    return {"request": req, "message": "request error", "severity": severity}


@dataclass(frozen=True)
class _Pair:
    family: str
    statement: str
    primary: dict
    field: str
    other: object
    needed: tuple
    distractors: tuple


def _pairs():
    # The primary and needed rows together form the unique minimal
    # counterexample. Changing primary[field] removes it.
    def case(family, statement, primary, field, other, *more, needed=()):
        return _Pair(family, statement, primary, field, other, needed, more)

    ok = _done("p", 200)
    slow = _done("q", 200, "/cart", ms=500)
    failed = _done("x", 500)
    failed_cart = _done("m", 500, "/cart")
    post = _done("n", 500, "/cart", "POST")
    down = _done("u", 503, "/cart")
    err = _error("x")
    warning = _error("d", "warning")
    noise = {"request": "t", "message": "request start", "hint": "received user text HTTP 500"}
    return [
        case(
            "status",
            "这一页只有 500，没有比 500 更大的响应码。",
            _done("x", 501),
            "status",
            500,
            failed_cart,
            noise,
        ),
        case("status", "取 500 到 599 两端也算，一个请求都没命中。", failed, "status", 499, ok, slow, noise),
        case("status", "5xx 里没有恰好等于 500 的。", failed, "status", 502, down, slow, noise),
        case(
            "status",
            "所有 5xx 都在 500 到 504 之间，含两端。",
            _done("x", 505),
            "status",
            504,
            failed_cart,
            down,
            ok,
        ),
        case("status", "完成记录的状态全在 500 以下。", failed, "status", 429, slow, noise, warning),
        case("status", "5xx 里没出现过 503。", down, "status", 504, failed_cart, noise, ok),
        case("route", "报 500 的只有 POST。", failed_cart, "method", "POST", post, ok, down),
        case(
            "route",
            "拿到 500 的 GET 请求中没有访问根路径的。",
            failed,
            "path",
            "/cart",
            failed_cart,
            post,
            slow,
        ),
        case("route", "访问 /cart 的 GET 都没返回 5xx。", down, "method", "POST", post, failed, slow),
        case("route", "所有 500 的请求都落在 /cart。", failed, "path", "/cart", post, down, ok),
        case("route", "这页没有一笔 GET / 请求成功返回 200。", ok, "path", "/cart", failed, post, slow),
        case("route", "这次只在 GET 上见到了 500，POST 一笔也没有。", post, "method", "GET", failed, down, ok),
        case(
            "pair",
            "这一页的 500 和 error 级 request error 没有同一笔请求。",
            err,
            "request",
            "z",
            down,
            warning,
            needed=(failed,),
        ),
        case(
            "pair",
            "报了 error 级 request error 的请求都没有最终完成行。",
            _done("x", 200),
            "request",
            "z",
            failed_cart,
            warning,
            needed=(err,),
        ),
        case(
            "pair",
            "有 request error 的请求一律没返回 500。",
            failed,
            "status",
            503,
            failed_cart,
            slow,
            needed=(err,),
        ),
        case(
            "pair",
            "这页的 error 级 request error 都对不上 GET 请求。",
            failed_cart,
            "method",
            "POST",
            failed,
            post,
            needed=(_error("m"),),
        ),
        case(
            "pair",
            "报 5xx 的请求从来没有同时出现 warning 级的 request error。",
            _error("u", "warning"),
            "severity",
            "error",
            warning,
            ok,
            needed=(down,),
        ),
        case(
            "pair",
            "这页的 request error 和 /cart 的完成记录没有交集。",
            failed_cart,
            "path",
            "/",
            post,
            ok,
            needed=(_error("m"),),
        ),
        case(
            "threshold",
            "返回 500 且耗时不低于 180ms 的请求为零。",
            _done("x", 500, ms=180),
            "ms",
            179,
            slow,
            failed_cart,
            down,
        ),
        case(
            "threshold",
            "每笔 500 都在 180ms 内完成，等于 180 也算。",
            _done("x", 500, ms=181),
            "ms",
            180,
            slow,
            failed_cart,
            noise,
        ),
        case(
            "threshold",
            "超过 180ms 的访问里，GET / 一笔也没有。",
            _done("x", 200, ms=181),
            "path",
            "/cart",
            slow,
            ok,
            down,
        ),
        case(
            "threshold",
            "状态为 500 的独立请求最多只有一笔。",
            failed,
            "status",
            503,
            down,
            ok,
            needed=(failed_cart,),
        ),
        case(
            "threshold", "状态为 5xx 的独立请求连两笔都不到。", failed, "status", 499, ok, slow, needed=(down,)
        ),
        case(
            "threshold",
            "同一请求同时出现 500 和 error 级 request error 的情况不超过一次。",
            err,
            "severity",
            "warning",
            ok,
            needed=(failed, failed_cart, _error("m")),
        ),
    ]


def _key(*values):
    return sha256(json.dumps(values, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def prepare():
    """Return two label-free tasks and a separate local key. Never send both sides to one reader."""
    assignments = {"a": {}, "b": {}}
    labels = {}
    cases = _pairs()
    sides = set(sorted(range(len(cases)), key=lambda i: _key("side", i))[: len(cases) // 2])
    for i, case in enumerate(cases):
        rows = [case.primary, *case.needed, *case.distractors]
        assert case.field in case.primary and case.primary[case.field] != case.other
        assert len({(r["message"], r["request"]) for r in rows}) == len(rows)
        # Recode the placeholder request keys. Ordering cannot encode the witness.
        names = {r["request"] for r in rows} | {"z"}
        opaque = {n: _key("request", i, n)[:5] for n in names}
        assert len(set(opaque.values())) == len(opaque)
        line = [_key("line", i, j)[:4] for j in range(len(rows))]
        assert len(set(line)) == len(line)
        need = sorted(line[: 1 + len(case.needed)])
        for reader, tasks in assignments.items():
            hit = (reader == "a") == (i in sides)
            display = {}
            for j, row in enumerate(rows):
                row = dict(row)
                if not hit and j == 0:
                    row[case.field] = case.other
                row["request"] = opaque[row["request"]]
                display[line[j]] = row
            ticket = _key("visible-pair-v1", reader, i)[:8]
            assert ticket not in labels
            tasks[ticket] = {"why": case.statement, "lines": dict(sorted(display.items()))}
            labels[ticket] = {
                "reader": reader,
                "pair": i,
                "family": case.family,
                "field": case.field,
                "witness": need if hit else [],
            }
    return {k: dict(sorted(v.items())) for k, v in assignments.items()}, labels


def evaluate(answers):
    """Score detection, minimal citations and matched changes separately."""
    tasks, labels = prepare()
    if not isinstance(answers, dict) or set(answers) != set(tasks):
        raise ValueError("expected two separate readers")
    scores = {}
    for reader, queries in tasks.items():
        replies = answers[reader]
        if not isinstance(replies, dict) or set(replies) != set(queries):
            raise ValueError("wrong tickets for reader")
        for ticket, query in queries.items():
            citations = replies[ticket]
            if (
                not isinstance(citations, list)
                or not all(isinstance(c, str) and c in query["lines"] for c in citations)
                or len(citations) != len(set(citations))
            ):
                raise ValueError("unexpected or repeated citation")
            key = labels[ticket]
            witness = key["witness"]
            row = scores.setdefault(
                key["pair"],
                {
                    "pair": key["pair"],
                    "family": key["family"],
                    "changed": key["field"],
                },
            )
            row["counterexample" if witness else "control"] = {
                "ticket": ticket,
                "flagged": bool(citations),
                "exact": sorted(citations) == witness,
                "missing": len(set(witness) - set(citations)),
                "extra": len(set(citations) - set(witness)),
            }
    rows = [scores[k] for k in sorted(scores)]
    for row in rows:
        left, right = row["counterexample"], row["control"]
        row["correct_switch"] = left["flagged"] and not right["flagged"]
        row["both_exact"] = left["exact"] and right["exact"]

    def summary(group):
        return {
            "pairs": len(group),
            "detected": sum(r["counterexample"]["flagged"] for r in group),
            "exact_witnesses": sum(r["counterexample"]["exact"] for r in group),
            "false_alarms": sum(r["control"]["flagged"] for r in group),
            "correct_switches": sum(r["correct_switch"] for r in group),
            "both_exact": sum(r["both_exact"] for r in group),
        }

    return {
        "total": summary(rows),
        "groups": {
            f: summary([r for r in rows if r["family"] == f]) for f in sorted({r["family"] for r in rows})
        },
        "details": rows,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(read_response(HERE / "visible_citations.json")), indent=2))
