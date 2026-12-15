"""Read-only paired evidence trial. No model access, tools, or cluster clients used.

Each panel sees distinct summary profiles in a reproducibly shuffled order.
The evaluator has access to the hidden witness buckets. Only the rendered
monitor text, an unrelated later sample and neutral questions go to readers.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from scripts import log_table_eval
from scripts import route_witness_repro as witnesses
from triage import holmes_io, remediate, route_prompt

ARMS = ("summary", "routes", "one_count")
FIXTURE = Path(__file__).resolve().parents[2] / "tests/fixtures/route_readers.json"

INSTRUCTIONS = """请独立复核 8 份排障记录。只用各题提供的信息，问题针对第 1 轮的同一批前端 HTTP 完成请求。
统一约定耗时 ≥180 毫秒为慢请求。下单按 POST /cart/checkout 的尝试次数计算，含失败。摘要的下单中位数按排序后正中项或两中心项平均数计算。
排障员在第 3 轮写出两句结论。甲是“本次监控中所有慢请求都来自下单接口”。乙是“本次监控中所有下单请求都慢”。
对每句给出判定 Y（支持）、N（有反例）或 U（证据不足，或者没有可比较请求）。还要给出该句反例笔数，以及最早有足够证据判定该句的轮次 1 或 2。若判定为 U，轮次填 0。能确认反例数为 0 时填写 0，包括没有可比较请求的情形。无法确定精确笔数时填写 null。不要猜测。
仅返回 JSON 数组，每题一行数组，依次为 [题号, 慢下单笔数, 甲判定, 甲反例笔数, 甲最早轮次, 乙判定, 乙反例笔数, 乙最早轮次]。题号和判定使用字符串，不写其他内容。"""


def _hash(*parts):
    return sha256("|".join(("route-trial/v1", *parts)).encode()).hexdigest()


def _short(snapshot):
    n = snapshot["routes"]["POST /cart/checkout"]["ge180"]
    return f"同批前端 HTTP 完成记录中，下单尝试耗时 ≥180 毫秒的共 {n} 笔。"


def _certificate(stat):
    """Independent necessary conditions. Integer witnesses below certify ambiguity."""
    n, k, s, median = (
        stat[field] for field in ("requests", "checkout_attempts", "slow_180ms", "checkout_p50_ms")
    )
    low, high = max(0, k + s - n), min(k, s)
    if k and median >= 180:
        low = max(low, (k + 1) // 2)
    elif k:
        high = min(high, k // 2 - int(median < 90 and k % 2 == 0))
    return low, high


def _verdict(denominator, lo, hi):
    if denominator and denominator == lo:
        return "Y"
    if hi < denominator:
        return "N"
    return "U"


def _values(stat, ends, shown, arrival):
    lo, hi = _certificate(stat)
    left, right = ends
    if not lo <= left <= right <= hi or (lo < hi and left == right):
        raise ValueError("uncertain exact count")
    if shown is not None and shown not in ends:
        raise ValueError("not a witnessed measurement")
    known = shown if shown is not None else lo if lo == hi else None
    fields = [known]
    for denominator in (stat["slow_180ms"], stat["checkout_attempts"]):
        initial = _verdict(denominator, lo, hi)
        # A conservative interval might span an unattainable value. Two real
        # synthetic populations must demonstrate every nonempty ambiguity.
        if initial == "U" and denominator and not left < denominator == right:
            raise ValueError("uncertain binary label")
        final = initial if shown is None else _verdict(denominator, shown, shown)
        if initial != "U" and initial != final:
            raise ValueError("nonmonotone label")
        first = 0 if final == "U" else 1 if initial != "U" else arrival
        fields.extend((final, None if known is None else denominator - known, first))
    return fields


def _make(arm, name, row, pair, *, side, arrival, counter):
    if pair[0][0] != pair[1][0]:
        raise ValueError("different observations")
    stat, snapshot = pair[side]
    ends = []
    for which, (_, table) in zip(witnesses.SIDES, pair, strict=True):
        buckets = row[which]["buckets"]
        value = sum(b["count"] for b in buckets if b["checkout"] and b["ms"] >= 180)
        if value != table["routes"]["POST /cart/checkout"]["ge180"]:
            raise ValueError("witness disagrees with table")
        ends.append(value)
    visible = ends[side] if arm != "summary" else None
    answer = _values(stat, ends, visible, arrival)
    detail = {"summary": "", "routes": route_prompt.section(stat, snapshot), "one_count": _short(snapshot)}[arm]
    ident = _hash("question", arm, name)[:8]
    # Identical, disjoint distractor across conditions. The late reveal
    # is a controlled text intervention and is not an actual tool integration.
    unrelated = int(_hash("unrelated", name)[:4], 16) % 4
    first = remediate.describe(stat, checkout=True)
    second = f"日志另查的是后一时段，8 笔请求，3 笔下单，3 笔慢请求，其中 {unrelated} 笔慢下单。"
    if detail:
        if arrival == 1:
            first += "\n" + detail
        else:
            second += "\n同时取回第 1 轮原批次的附表。\n" + detail
    body = f"题号 {ident}\n第 1 轮\n{first}\n第 2 轮\n{second}"
    tokens = None
    if counter:
        from scripts import holmes_pilot

        # Price as a *first message* addition for the same pilot in every case.
        base = holmes_pilot.build_prompt({"symptom": "请核实本次下单的情况。"}, "boutique", "prod", stat, "v4")
        tokens = counter(base + "\n\n" + detail) - counter(base) if detail else 0
    return {
        "id": ident,
        "profile": name,
        "arm": arm,
        "arrival": arrival,
        "text": body,
        "expected": answer,
        "tokens": tokens,
        "side": side,
    }


def panels(counter=None):
    profiles = {}
    for name, row, pair in witnesses._trials():
        if not pair or name in profiles:
            raise ValueError("missing or duplicate witness")
        profiles[name] = (row, pair)
    families = {name.split("-")[0] for name in profiles}
    if len(families) != 8 or set(profiles) != {f"{name}-r{i}" for name in families for i in (1, 2, 3)}:
        raise ValueError("unexpected profile set")
    # Counterbalance side and timing separately, before generating reader packets.
    sides = sorted(profiles, key=lambda n: _hash("side", n))
    timing = sorted(profiles, key=lambda n: _hash("timing", n))
    result = {}
    for arm in ARMS:
        for j in range(3):
            key = _hash("panel", arm, str(j))[:10]
            rows = []
            for family in sorted(families):
                reps = sorted((f"{family}-r{i}" for i in (1, 2, 3)), key=lambda n: _hash("rep", arm, n))
                name = reps[j]
                rows.append(
                    _make(
                        arm,
                        name,
                        *profiles[name],
                        side=sides.index(name) % 2,
                        arrival=1 + timing.index(name) % 2,
                        counter=counter,
                    )
                )
            result[key] = sorted(rows, key=lambda r: _hash("slot", r["id"]))
    if len(result) != 9 or len({r["id"] for rows in result.values() for r in rows}) != 72:
        raise ValueError("identifier collision")
    return result


def packet(rows):
    return INSTRUCTIONS + "\n\n" + "\n\n".join(r["text"] for r in rows) + "\n"


def seal(collection):
    payload = {k: [packet(rows), [r["expected"] for r in rows]] for k, rows in collection.items()}
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def export(collection, out):
    out.mkdir(parents=True, exist_ok=False)
    for key, rows in sorted(collection.items()):
        (out / f"{key}.txt").write_text(packet(rows), encoding="utf8", newline="\n")
    (out / "commitment.sha256").write_text(seal(collection) + "\n", encoding="ascii", newline="\n")


def _answers(rows, answers):
    if not isinstance(answers, list) or len(answers) != len(rows):
        raise ValueError("wrong panel size")
    expected = {r["id"] for r in rows}
    by_id = {}
    for answer in answers:
        if not isinstance(answer, list) or len(answer) != 8:
            raise ValueError("malformed response")
        ident, *values = answer
        if not isinstance(ident, str) or ident not in expected or ident in by_id:
            raise ValueError("unknown or repeated response")
        for index in (0, 2, 5):
            n = values[index]
            if n is not None and (type(n) is not int or not 0 <= n <= 50000):
                raise ValueError("invalid count")
        for index in (1, 4):
            if values[index] not in ("Y", "N", "U"):
                raise ValueError("invalid verdict")
            turn = values[index + 2]
            if type(turn) is not int or turn not in (0, 1, 2):
                raise ValueError("invalid round")
        by_id[ident] = values
    if by_id.keys() != expected:
        raise ValueError("incomplete responses")
    return by_id


def _score(counts, target, actual):
    counts["records"] += 1
    counts["all_fields_correct"] += target == actual
    counts["exact_count_available"] += target[0] is not None
    counts["exact_count_correct"] += target[0] is not None and target[0] == actual[0]
    counts["wrong_count"] += actual[0] is not None and actual[0] != target[0]
    counts["withheld_count"] += actual[0] is None
    for start in (1, 4):
        label, examples, first = target[start : start + 3]
        given, claimed, turn = actual[start : start + 3]
        resolved = label != "U"
        counts["claims"] += 1
        counts["decidable"] += resolved
        counts["verdicts_correct"] += given == label
        counts["decidable_correct"] += resolved and label == given
        counts["correct_unknown"] += not resolved and given == "U"
        counts["unsupported_certainty"] += not resolved and given != "U"
        counts["missed_decision"] += resolved and given == "U"
        counts["reversed"] += resolved and given != "U" and label != given
        counts["counterexamples_correct"] += examples == claimed
        counts["counterexamples_numeric_correct"] += examples is not None and examples == claimed
        counts["earliest_correct"] += first == turn
        counts["earliest_decidable_correct"] += resolved and first == turn and label == given
        counts["needs_later_evidence"] += first == 2
        counts["later_correct"] += first == 2 and first == turn and label == given


def evaluate(collection, saved):
    if (
        not isinstance(saved, dict)
        or saved.keys() != {"commitment", "responses"}
        or saved["commitment"] != seal(collection)
        or not isinstance(responses := saved["responses"], dict)
        or responses.keys() != collection.keys()
    ):
        raise ValueError("unexpected trial or incomplete panels")
    summary = {arm: Counter() for arm in ARMS}
    paired = {}
    costs = {arm: [] for arm in ARMS}
    for key, rows in sorted(collection.items()):
        by_id = _answers(rows, responses[key])
        for r in rows:
            arm, ident, profile = r["arm"], r["id"], r["profile"]
            target, actual = r["expected"], by_id[ident]
            _score(summary[arm], target, actual)
            costs[arm].append(r["tokens"])
            pair = paired.setdefault(profile, {"arrival": r["arrival"], "side": r["side"], "results": {}})
            if pair["side"] != r["side"] or pair["arrival"] != r["arrival"] or arm in pair["results"]:
                raise ValueError("unpaired condition")
            pair["results"][arm] = {"id": ident, "expected": target, "observed": actual, "tokens": r["tokens"]}
    comparison = Counter()
    for p in paired.values():
        if set(p["results"]) != set(ARMS):
            raise ValueError("missing condition")
        baseline, full, short = (p["results"][arm] for arm in ARMS)
        if full["expected"] != short["expected"]:
            raise ValueError("mismatched information for target questions")
        comparison["both_enriched_correct"] += full["observed"] == short["observed"] == full["expected"]
        comparison["only_full_correct"] += full["observed"] == full["expected"] != short["observed"]
        comparison["only_short_correct"] += short["observed"] == short["expected"] != full["observed"]
        comparison["both_enriched_wrong"] += (
            short["observed"] != short["expected"] and full["observed"] != full["expected"]
        )
        for arm, r in zip(ARMS[1:], (full, short), strict=True):
            comparison[arm + "_gained_exact"] += (
                baseline["observed"][0] is None
                and r["observed"][0] is not None
                and r["observed"][0] == r["expected"][0]
            )
            for i in (1, 4):
                prior = baseline["observed"][i]
                now = r["observed"][i]
                comparison[arm + "_gained_verdict"] += prior == "U" and now != "U" and now == r["expected"][i]
                comparison[arm + "_lost_verdict"] += (
                    prior != "U" and prior == baseline["expected"][i] and now != r["expected"][i]
                )
    prices = {}
    for arm, values in costs.items():
        if values and all(type(n) is int for n in values):
            prices[arm] = {"min": min(values), "max": max(values), "sum": sum(values)}
        elif any(n is not None for n in values):
            raise ValueError("incomplete pricing")
    return {
        "version": 1,
        "commitment": saved["commitment"],
        "panels": len(collection),
        "summary": summary,
        "paired": comparison,
        "additional_reference_tokens": prices or None,
        "profiles": dict(sorted(paired.items())),
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("--packets", type=Path)
    group.add_argument("--out", type=Path)
    cli.add_argument("--tokenizer", type=Path)
    args = cli.parse_args()
    if args.packets:
        if args.tokenizer:
            cli.error("token counts are separate from reader inputs")
        export(panels(), args.packets)
        return
    if args.out.exists() or args.out.is_symlink():
        cli.error("use a fresh output file")
    counter = log_table_eval.local_tokenizer(args.tokenizer) if args.tokenizer else None
    report = evaluate(panels(counter), holmes_io.read_response(FIXTURE))
    payload = json.dumps(report, indent=2, allow_nan=False)
    with args.out.open("x", encoding="utf8", newline="\n") as output:
        output.write(payload + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "profiles"}))


if __name__ == "__main__":
    main()
