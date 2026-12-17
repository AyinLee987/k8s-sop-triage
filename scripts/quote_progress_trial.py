"""Compare bounded early stopping for one statement and a shared set of statements.

Fresh, local Go captures only. Stop decisions see no scenario labels.
Count separate probes, requests and wire bytes without estimating model costs.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from experiments.business import quote_batch
from scripts import quote_capture, quote_inquiry_trial, quote_report_trial
from triage import holmes_io, quote_statement

_BATCHES = {"all": 64, "sixteen": 16, "eight": 8, "four": 4, "eight_then_rest": 8}


def _require(ok):
    if not ok:
        raise ValueError("inconsistent bounded review")


def _review(session, claim, policy):
    n = len(session.requests)
    block = quote_report_trial._report(n, claim)
    before = deepcopy(block)
    first = policy == "eight_then_rest"
    result = session.verify(
        block, session.receipts, batch_size=_BATCHES[policy], max_requests=n, max_calls=1 if first else n
    )
    if first and result.stop == "budget":
        result = session.verify(block, result.receipts, batch_size=64, max_calls=2, max_requests=n)
    _require(result.stop == "decided" and result.receipts == session.receipts)
    draft = session.preview(block, result.receipts)
    _require(holmes_io._same_json(block, before))
    if draft:
        _require(result.check.state == "counterexample")
        before["root_causes"][0]["evidence"][1] = result.check.replacement
        _require(holmes_io._same_json(draft, before))
    else:
        _require(result.check.state == "confirmed" and result.checked == n and not result.check.replacement)
    return result


def _freeze(api, logs, group, policy, claims):
    session = quote_capture._Panel(api, logs, group, grouped=True)
    outcomes = [_review(session, c, policy) for c in claims]
    # Only now inspect the independent receipt sequence. No reply may count
    # as a new request when the next claim reuses this session.
    receipts = session.receipts
    last = outcomes[-1]
    _require(last.calls == len(receipts) - 1 == len(session._keys))
    ids = tuple(k for batch in session._keys for k in batch)
    _require(ids == session.requests[: last.checked] and len(ids) == last.checked)
    positions = {}
    history, messages = session._saved
    sizes = []
    for call, receipt in enumerate(receipts[1:], 2):
        request, reply = messages[2 * call - 2 : 2 * call]
        size = len(request["tool_calls"][0]["function"]["arguments"].encode()) + len(reply["content"].encode())
        _require(size == receipt.size and receipt.call == call)
        sizes.append(size)
        data = holmes_io.parse_object(history[call - 1]["result"]["data"])
        for row, cluster in enumerate(data["rows"], 1):
            for member, key in enumerate(cluster["requests"], 1):
                _require(key not in positions and key in session._keys[call - 2])
                positions[key] = (call, row, member)
    _require(set(positions) == set(ids))
    _require(all(outcome.receipts == receipts[: outcome.calls + 1] for outcome in outcomes))
    return outcomes, [positions[k] for k in ids], sizes


def _score(observations, claims, frozen, policy):
    outcomes, positions, sizes = frozen
    n = len(observations)
    checked = len(positions)
    _require(0 < checked <= n and sizes)
    stats = Counter(
        frontend=1,
        probes=len(sizes),
        checked=checked,
        available=n,
        bytes=sum(sizes),
        saved=n - checked,
        stopped_early=int(checked < n),
        confirmed=0,
        corrected=0,
    )
    expected = 0
    cap = _BATCHES[policy]
    for claim, result in zip(claims, outcomes, strict=True):
        check = result.check
        _require(check.claim == claim and check.total == n and result.checked <= checked)
        bad = [i for i, row in enumerate(observations) if claim in quote_report_trial._FALSE[row["case"]]]
        # Independent stopping bound. A second claim can reuse any previous
        # observation but cannot undo a probe or require one after a decision.
        required = bad[0] + 1 if bad else n
        expected = max(expected, min(n, ((required + cap - 1) // cap) * cap))
        calls = (expected + cap - 1) // cap
        if policy == "eight_then_rest" and expected > cap:
            expected, calls = n, 2
        _require(result.checked == expected and result.calls == calls)
        _require(check.refuted == sum(i < result.checked for i in bad))
        if bad:
            i = bad[0]
            _require(result.checked > i and check.state == "counterexample")
            call, row, member = positions[i]
            _require(call <= result.calls + 1)
            cite = f"第 {2 * i + 1}、{2 * i + 2} 行对应补查 #{call} 第 {row} 组第 {member} 笔。"
            _require(cite in check.replacement)
            stats["corrected"] += 1
        else:
            _require(result.checked == n and check.state == "confirmed" and check.confirmed == n)
            stats["confirmed"] += 1
    _require(checked == expected and len(sizes) == outcomes[-1].calls)
    return stats


def measure(api, logs, groups):
    _require(len(groups) == 9)
    claims = tuple(quote_statement.CLAIMS)
    summary = {}
    dispatches = Counter()
    for scope, sets in (("individual", [(c,) for c in claims]), ("shared", [claims])):
        summary[scope] = {}
        for policy in _BATCHES:
            frozen = [
                (group["observations"], subset, _freeze(api, logs, group, policy, subset))
                for group in groups
                for subset in sets
            ]
            totals = Counter()
            for rows, subset, sample in frozen:
                totals.update(_score(rows, subset, sample, policy))
            _require(totals["confirmed"] == 24 and totals["corrected"] == 21)
            totals["max_bytes"] = max(max(sample[2]) for _, _, sample in frozen)
            dispatches.update({k: totals[k] for k in ("frontend", "probes")})
            summary[scope][policy] = dict(totals)
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {"dispatches": dict(dispatches), "strategies": summary}


def run(source, logs_source, frontend, repeats=1):
    return quote_inquiry_trial._repeat(source, logs_source, frontend, repeats, quote_batch.capture, measure)


def main(argv=None):
    quote_inquiry_trial._main(argv, __doc__, run)


if __name__ == "__main__":
    main()
