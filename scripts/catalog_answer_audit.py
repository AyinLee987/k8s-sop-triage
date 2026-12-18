"""Compare the two pending-answer checks to local retrospective notes and paired controls."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_log_windows_audit as audit
from triage import (
    cart_claim,
    cart_decision_review,
    catalog_answer,
    catalog_coach,
    catalog_scope,
    decision_format,
    trajectory,
)

_require = audit._require


def _neutral(pending, check):
    source = pending["content"]
    report = cart_claim._report(pending)
    if check["kind"] == "product_route":
        rows = source.splitlines(keepends=True)
        index = check["line"] - 1
        line = rows[index]
        rows[index] = "无法由输出编号数推断商品页调用推荐的频率。" + line[len(line.rstrip()) :]
        content = "".join(rows)
    else:
        field, index = check["field"].split(".")
        _require(field == "unexplained")
        old = json.dumps(report[field][int(index)], ensure_ascii=False)
        report[field][int(index)] = "前端在收到推荐编号后逐个查询商品详情，分段耗时尚不清楚。"
        _require(source.count(old) == 1)
        content = source.replace(old, json.dumps(report[field][int(index)], ensure_ascii=False))
    changed = {**pending, "content": content}
    _require(content != source and cart_claim._report(changed) == report)
    return changed


def _controls(prefix, pending, check, record, counts):
    _require(catalog_answer.review(prefix, _neutral(pending, check)) is None)
    counts["neutral_silent"] += 1
    arrivals = audit.tool_coach._arrivals(prefix, latest_only=False)
    records = {r["tool_call_id"]: r for r in record["tool_calls"]}
    _require(len(records) == len(record["tool_calls"]))
    expected = {check[k]["issued"]: check[k]["returned"] for k in ("image", "lists", "frontend") if k in check}
    replies = [m["tool_call_id"] for m in prefix if m["role"] == "tool"]
    groups = {"image": set(), "lists": set(), "frontend": set()}
    for pos, req, reply in arrivals:
        if pos["issued"] in expected:
            _require(cart_decision_review._confirmed(records[req["id"]], req, reply))
            _require(replies[expected[pos["issued"]] - 1] == req["id"])
            counts["receipts"] += 1
        fn = req["function"]
        if fn["name"] == catalog_coach._TABLE:
            args = catalog_coach.query_review._object(fn["arguments"]) or {}
            if args.get("kind") == "pods":
                groups["image"].add(req["id"])
        if fn["name"] == catalog_coach._LOG:
            args = catalog_coach.query_review._object(fn["arguments"])
            service = catalog_coach.log_stages._scope(args)
            if service == catalog_scope._REC:
                groups["lists"].add(req["id"])
            if service == "frontend":
                groups["frontend"].add(req["id"])
    _require(counts["receipts"] == len(expected))
    for which, cids in groups.items():
        _require(cids)
        withheld = [
            dict(msg, status="error", content="")
            if msg["role"] == "tool" and msg["tool_call_id"] in cids
            else msg
            for msg in prefix
        ]
        reduced = catalog_answer.review(withheld, pending)
        if which == "frontend" and check["kind"] == "caller":
            _require(reduced == check)
            counts["unrelated_withheld_retained"] += 1
        else:
            _require(reduced is None)
            counts["required_withheld_silent"] += 1
    _require(catalog_answer.review(prefix, pending) == check)


def _freeze(record):
    _require(not audit.grading_feedback.FIELDS.intersection(record))
    _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
    h = audit.holmes_io.evidence_history(record)
    _require(h and audit.holmes_io.terminal_problem(record, record.get("result")) is None)
    prefix = h[:-1]
    turns, _ = audit.dispatch_review._inventory(prefix, complete=True)
    stats = Counter(answers=1, decisions=turns + 1)
    for i, msg in enumerate(h):
        if msg["role"] != "assistant":
            continue
        _require("token_count" not in msg or (type(msg["token_count"]) is int and msg["token_count"] >= 0))
        current = {k: v for k, v in msg.items() if k != "token_count"}
        check = catalog_answer.review(h[:i], current)
        if i < len(prefix):
            _require(current["tool_calls"] and check is None)
            stats["tool_silent"] += 1
    _require(stats["tool_silent"] == turns)
    stats["parsed"] = int(cart_claim._report(current) is not None)
    if not stats["parsed"]:
        result = decision_format.inspect(current)
        _require(result and not result["scope_supported"])
        reason = (
            "multiple_blocks" if result["readable"] and result["framing"] == "multiple" else result["final"]
        )
        _require(reason in {"multiple_blocks", "nonfinal", "malformed"})
        stats["skipped_" + reason] += 1
    if check:
        stats[check["kind"]] += 1
        stats["alerts"] += 1
        _controls(prefix, current, check, record, stats)
    # Only now consult the archive-based checker. It shares the premise patterns.
    prior = catalog_scope.inspect(record, trajectory.review(record))
    _require(bool(check) == bool(prior))
    if check:
        _require(check["turn"] == turns + 1 == prior["claim_turn"])
        _require(check["kind"] == prior.get("kind", "caller"))
        _require(check["related"] == prior["review_related"])
        _require(check["visible_from"] == prior["context_from"])
        _require(check.get("line") == prior.get("line") and check["field"] == prior.get("field", "preamble"))
        stats["same_location"] += 1
    usage, _ = audit.trajectory_cost.audit(record)
    return {"counts": stats, "total_tokens": usage["total_tokens"]}


def collect():
    screens, labels, checks = audit.dispatch_coverage._checked(_freeze)
    counts = Counter()
    for name, screen in screens.items():
        row = screen["counts"]
        counts.update(row)
        counts["original_failed"] += int(not labels[name]["passed"])
        counts["alerts_original_failed"] += int(bool(row["alerts"]) and not labels[name]["passed"])
    counts["unparsed"] = counts["answers"] - counts["parsed"]
    return {"version": 1, "sent": 0, **checks, "counts": counts}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - keep private details out of diagnostic output
        raise SystemExit("Could not verify the recommendation premise checks.") from None
