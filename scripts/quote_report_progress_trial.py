"""Check one coherent draft after a deliberately out-of-order manual lookup."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from experiments.business import quote_batch
from scripts import quote_capture, quote_inquiry_trial, quote_report_trial
from triage import holmes_io, quote_statement


def _require(ok):
    if not ok:
        raise ValueError("invalid multi-claim quote review")


def _report(n, claims):
    block = quote_report_trial._report(n, claims[0])
    items = block["root_causes"][0]["evidence"]
    for claim in claims[1:]:
        items.append(quote_statement.scope(n) + quote_statement.CLAIMS[claim])
    return block


def _positions(session, grouped):
    # Independently index the actual returned order. A reverse backend can
    # produce different locations from the order in the lookup request.
    positions = {}
    for call, entry in enumerate(session._saved[0][1:], 2):
        rows = holmes_io.parse_object(entry["result"]["data"])["rows"]
        for number, row in enumerate(rows, 1):
            members = row["requests"] if grouped else [row["request"]]
            for member, key in enumerate(members, 1):
                pos = session.requests.index(key)
                _require(pos not in positions)
                place = f"第 {number} 组第 {member} 笔" if grouped else f"第 {number} 条"
                positions[pos] = (call, f"第 {2 * pos + 1}、{2 * pos + 2} 行对应补查 #{call} {place}。")
    return positions


def _freeze(session, claims, grouped):
    n = len(session.requests)
    block = _report(n, claims)
    before = deepcopy(block)
    session.probe(session.requests[4:6])
    early = session.verify_report(block, session.receipts, batch_size=8, max_calls=1, max_requests=n)
    _require(early.stop == "budget" and early.calls == 1 and early.checked == 2)
    _require(session.preview_report(block, early.receipts) is None)
    final = session.verify_report(block, early.receipts, batch_size=8, max_calls=n, max_requests=n)
    draft = session.preview_report(block, final.receipts)
    _require(session.preview_report(block, early.receipts) is None)
    _require(session.inspect_report(block, early.receipts) is None)
    _require(holmes_io._same_json(block, before) and final.receipts == session.receipts)
    _require(final.stop == "decided" and final.calls == len(final.receipts) - 1 == len(session._keys))
    _require(early.receipts == final.receipts[:2])
    positions = _positions(session, grouped)
    _require(len(positions) == final.checked)
    return before, early, final, draft, positions


def _fact(row, claim):
    """Expected witness from the Go tap, independently of the tool projection."""
    if claim == "registered":
        return f"该接收端只注册了 {row['registered']}。"
    if row["handled"] == 0:
        return "报价方法的进入次数为 0。"
    if claim == "returned":
        return "报价方法返回 OK。"
    _require(claim in ("continuous", "recovery"))
    return (
        f"报价方法返回 {row['method_return']}。服务端拦截器返回 {row['dispatch_return']}。"
        f"内层客户端返回 {row['inner_client']}。调用方返回 Unimplemented。"
    )


def _score(rows, claims, frozen):
    block, early, final, draft, positions = frozen
    n = len(rows)
    _require(n in (8, 38) and block == _report(n, claims))
    order = [4, 5] + [i for i in range(n) if i not in (4, 5)]
    _require(set(positions) == set(order[: final.checked]))
    for j, i in enumerate(order[: final.checked]):
        _require(positions[i][0] == (2 if j < 2 else 3 + (j - 2) // 8))
    expected = deepcopy(block)
    stats = Counter(pages=1, probes=final.calls, checked=final.checked, drafts=int(draft is not None))
    needed = 2
    for j, (claim, first, last) in enumerate(zip(claims, early.checks, final.checks, strict=True), 1):
        bad = {i for i, row in enumerate(rows) if claim in quote_report_trial._FALSE[row["case"]]}
        needed = max(needed, next((k for k, i in enumerate(order, 1) if i in bad), n))
        for check, limit in ((first, early.checked), (last, final.checked)):
            seen = bad.intersection(order[:limit])
            state = "counterexample" if seen else "confirmed" if limit == n else "unknown"
            _require((check.cause, check.evidence, check.claim) == (0, j, claim))
            _require(check.total == n and check.refuted == len(seen) and check.state == state)
            if seen:
                i = min(seen)
                expected_text = quote_statement.scope(n) + "其中" + positions[i][1] + _fact(rows[i], claim)
                _require(check.replacement == expected_text)
            else:
                _require(check.replacement is None)
        if bad:
            expected["root_causes"][0]["evidence"][j] = last.replacement
            stats["corrected"] += 1
        else:
            _require(last.confirmed == n)
            stats["confirmed"] += 1
        if first.replacement:
            stats["early_counterexamples"] += 1
            stats["changed_count"] += int(first.refuted != last.refuted)
            old = min(bad.intersection(order[: early.checked]))
            new = min(bad.intersection(order[: final.checked]))
            stats["moved_citation"] += int(old != new)
    extra = (needed - 2 + 7) // 8
    _require(final.calls == 1 + extra and final.checked == min(n, 2 + 8 * extra))
    _require(holmes_io._same_json(draft, expected if expected != block else None))
    return stats


def measure(api, logs, groups):
    _require(len(groups) == 9)
    dispatches = Counter()
    formats = {}
    for name, grouped in (("plain", False), ("grouped", True)):
        sessions = quote_capture._sessions(api, logs, groups, grouped=grouped)
        claims = tuple(quote_statement.CLAIMS)
        frozen = [_freeze(session, claims, grouped) for session in sessions]
        stats = Counter()
        for group, sample in zip(groups, frozen, strict=True):
            stats.update(_score(group["observations"], claims, sample))
        _require(stats["corrected"] == 21 and stats["confirmed"] == 24)
        dispatches.update(frontend=stats["pages"], probes=stats["probes"])
        formats[name] = dict(stats)
    _require(formats["plain"] == formats["grouped"])
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {"dispatches": dict(dispatches), "formats": formats}


def run(source, logs_source, frontend, repeats=1):
    return quote_inquiry_trial._repeat(source, logs_source, frontend, repeats, quote_batch.capture, measure)


def main(argv=None):
    quote_inquiry_trial._main(argv, __doc__, run)


if __name__ == "__main__":
    main()
