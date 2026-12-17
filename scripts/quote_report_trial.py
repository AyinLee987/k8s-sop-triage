"""Exercise one exact v4 evidence edit per controlled universal claim. No model or cluster."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from experiments.business import quote_batch
from scripts import quote_batch_trial, quote_inquiry_trial, quote_probe_dispatch
from triage import holmes_io, quote_statement, quote_targets

_ARMS = ("none", "first", "first8", "spread8", "all")
# Independent labels for the controlled worlds. Scoring happens only after
# all proposed edits have been produced from the returned pages.
_FALSE = {
    "handler": set(),
    "recover_both": {"continuous", "recovery"},
    "after": {"returned", "continuous"},
    "client": {"returned", "continuous"},
    "payment": {"entered", "returned", "registered", "continuous"},
    "recommendation": {"entered", "returned", "registered", "continuous"},
    "interceptor": {"entered", "returned", "continuous"},
}
_CONTROL = "各次请求的实际接收端仍需逐笔核对。"


def _require(ok):
    if not ok:
        raise ValueError("unverified quote report trial")


def _report(n, claim):
    return {
        "root_causes": [
            {
                "object": "frontend",
                "role": "primary",
                "mechanism": "unknown",
                "cause": "GET /cart 在获取运费报价时收到错误。",
                "confidence": "low",
                "evidence": [
                    "前端记录了请求错误和完成状态。",
                    quote_statement.scope(n) + quote_statement.CLAIMS[claim],
                ],
                "explains": "所列购物车请求返回 500。",
                "alternatives": [],
            }
        ],
        "not_causes": [],
        "unexplained": ["服务配置是否发生过变更尚不确定。"],
        "explanation": "此处只复核本次查询中有配对记录的请求。",
    }


def _indexes(arm, n):
    if arm == "none":
        return ()
    if arm == "first":
        return (0,)
    if arm == "first8":
        return tuple(range(min(8, n)))
    if arm == "spread8" and n > 8:
        return tuple(i * (n - 1) // 7 for i in range(8))
    _require(arm in ("spread8", "all"))
    return tuple(range(n))


def _freeze(session, read, arm):
    session.frontend()
    first = deepcopy(session.messages)
    (group,) = quote_targets.fresh(first)
    n = len(group.targets)
    reports = [_report(n, kind) for kind in quote_statement.CLAIMS]
    indexes = _indexes(arm, n)
    batches = ()
    size = 0
    if indexes:
        ids = tuple(group.targets[i].request for i in indexes)
        result = session.batch(list(ids), read)
        batches = ((ids, result),)
        size = quote_inquiry_trial._bytes(session)
    _require(session.reads == 1 + int(bool(indexes)) == len(session.history))
    _require(holmes_io._same_json(first, session.messages[:2]))
    frozen = []
    for block in reports:
        original = deepcopy(block)
        check = quote_statement.inspect(block, first, batches)
        draft = quote_statement.preview(block, first, batches)
        _require(check is not None and holmes_io._same_json(original, block))
        if draft is not None:
            expected = deepcopy(original)
            expected["root_causes"][0]["evidence"][1] = check.replacement
            _require(holmes_io._same_json(expected, draft) and check.state == "counterexample")
            _require(quote_statement.preview(draft, first, batches) is None)
        else:
            _require(check.state in ("confirmed", "unknown") and check.replacement is None)
        frozen.append(check)
    # Out-of-scope prose must not be changed even when a counterexample exists.
    other = deepcopy(reports[0])
    other["root_causes"][0]["evidence"][1] = quote_statement.scope(n) + _CONTROL
    _require(quote_statement.inspect(other, first, batches) is None)
    return first, indexes, frozen, size


def _score(rows, indexes, checks):
    result = Counter(
        reports=0,
        false_claims=0,
        corrected=0,
        confirmed=0,
        unresolved_false=0,
        unresolved_true=0,
        false_edits=0,
        wrong_confirmations=0,
    )
    for name, check in zip(quote_statement.CLAIMS, checks, strict=True):
        _require((check.claim, check.cause, check.evidence, check.total) == (name, 0, 1, len(rows)))
        bad = {i for i, row in enumerate(rows) if name in _FALSE[row["case"]]}
        cited = [i for i in indexes if i in bad]
        _require(check.refuted == len(cited))
        result["reports"] += 1
        result["false_claims"] += int(bool(bad))
        if check.state == "counterexample":
            result["corrected" if bad else "false_edits"] += 1
            i = cited[0]
            # Go emits four lines per request. The visible filter keeps the
            # last two, and the receiver deliberately reverses its rows.
            position = len(indexes) - indexes.index(i)
            _require(f"第 {2 * i + 1}、{2 * i + 2} 行对应补查 #2 第 {position} 条。" in check.replacement)
        elif check.state == "confirmed":
            _require(len(indexes) == len(rows))
            result["wrong_confirmations" if bad else "confirmed"] += 1
        else:
            _require(check.state == "unknown")
            result["unresolved_false" if bad else "unresolved_true"] += 1
    return result


def measure(api, logs, groups):
    _require(len(groups) == 9)
    baselines = {}
    totals = {}
    dispatches = Counter(frontend=0, probes=0)
    for arm in _ARMS:
        totals[arm] = Counter(probes=0, requests_checked=0, bytes=0)
        for group in groups:
            session = quote_probe_dispatch.BatchSession(api, logs, group["lines"])
            first, indexes, checks, size = _freeze(session, quote_batch_trial._reader(group), arm)
            n = checks[0].total
            _require(holmes_io._same_json(first, baselines.setdefault(n, first)))
            score = _score(group["observations"], indexes, checks)
            _require(not score["false_edits"] and not score["wrong_confirmations"])
            totals[arm].update(score)
            totals[arm].update(probes=session.reads - 1, requests_checked=len(indexes), bytes=size)
            dispatches.update(frontend=1, probes=session.reads - 1)
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {"dispatches": dict(dispatches), "strategies": {arm: dict(t) for arm, t in totals.items()}}


def run(source, logs_source, frontend, repeats=1):
    return quote_inquiry_trial._repeat(source, logs_source, frontend, repeats, quote_batch.capture, measure)


def main(argv=None):
    quote_inquiry_trial._main(argv, __doc__, run)


if __name__ == "__main__":
    main()
