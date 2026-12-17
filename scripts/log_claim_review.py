"""Trace tool failures to observed pages and report subjects in the local learning cohort."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_comparison, trajectory_cost
from triage import holmes_io, log_claim_evidence, trajectory


def _require(ok):
    if not ok:
        raise ValueError("cannot reconcile log claim review")


def review(raw):
    check = dispatch_comparison.audit(raw)
    view = log_claim_evidence.audit(raw)
    expected = {r["call"]: r for r in check["rows"] if (r["after"] or "").startswith("log_")}
    if view["state"] == "abstain":
        # An unverifiable terminal report cannot support name comparisons.
        # Never convert a failed evidence check on a readable run into zero hits.
        _require(trajectory.review(raw)["state"] not in {"review", "no_flags"})
        return view
    _require({r["call"] for r in view["rows"]} == expected.keys())
    for row in view["rows"]:
        source = expected[row["call"]]
        _require(source["after"] == "log_" + row["defect"])
        _require(all(row[k] == source[k] for k in ("call", "turn", "visible_from")))
    return view


def summarize(runs):
    items = [row for run in runs.values() for row in run["rows"]]
    pages = [page for item in items for page in item["pages"] if page["same_pod"]]
    return {
        "runs": len(runs),
        "reviewed": sum(v["state"] == "ready" for v in runs.values()),
        "affected_runs": sum(bool(v["rows"]) for v in runs.values()),
        "failures": len(items),
        "after": dict(sorted(Counter(r["status"] for r in items).items())),
        "with_prior": sum(any(p["same_pod"] and p["phase"] == "prior" for p in r["pages"]) for r in items),
        "with_later": sum(any(p["same_pod"] and p["phase"] == "later" for p in r["pages"]) for r in items),
        "same_pod_links": dict(sorted(Counter(p["phase"] for p in pages).items())),
        "root_mentions": sum(any(c["id"].startswith("root_causes.") for c in r["claims"]) for r in items),
        "exclusion_mentions": sum(any(c["id"].startswith("not_causes.") for c in r["claims"]) for r in items),
        "log_mentions": sum(any(c["mentions_logs"] for c in r["claims"]) for r in items),
    }


def collect(*, pairing=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    runs = {}
    for path in paths:
        raw = holmes_io.read_response(path)
        view = review(raw)
        if pairing:
            from triage import checkout_pairing

            view["checkout_retries"] = checkout_pairing.inspect(raw) if view["rows"] else []
        runs[path.stem] = view
    return {"version": 2 if pairing else 1, "summary": summarize(runs), "runs": runs}


def _timing(page):
    heading = (
        f"  #{page['failure']} → #{page['call']}，第 {page['visible_from']} 轮看到 "
        f"{page['shown']}/{page['available']} 行，省略 {page['omitted']} 行。"
    )
    timing = page["timing"]
    if not timing:
        return [heading + "无法核对页内配对。"]
    lines = "、".join(map(str, timing["variable_lines"])) or "无"
    lo = timing["min_twice_median_ns"] / 2_000_000
    hi = timing["max_twice_median_ns"] / 2_000_000
    old = page["same_prior_markers"]
    return [
        heading,
        (
            f"  假设可见行能在本页全部配完，{timing['pairs_per_matching']} 对有 {timing['matchings']} 种配法，"
            f"其中 {timing['shared_pairs']} 对在所有配法中相同。配对有歧义的行号为 {lines}。"
        ),
        (
            f"  下单入口至支付通过的页内间隔中位数范围为 {lo:.3f} 至 {hi:.3f} 毫秒。"
            "仅按时间顺序配对，未验证交易或 RPC 身份。"
        ),
        "  无法比较先前页面。"
        if old is None
        else f"  在先前可核对的同 Pod 页中找到 {old} 行同时间同标记的记录。",
    ]


def render(data):
    s = data["summary"]
    out = [
        f"{s['runs']} 份调查中有 {s['reviewed']} 份可核对最终报告，定位到 {s['failures']} 次日志参数错误。",
        f"其中 {s['with_prior']} 次发出前已有同 Pod 日志页，{s['with_later']} 次看到报错后又查到同 Pod 日志页。",
        f"对象名出现在根因项的有 {s['root_mentions']} 次，出现在排除项的有 {s['exclusion_mentions']} 次。",
    ]
    phase = {"prior": "已见", "parallel": "交叠", "later": "后查"}
    kind = {
        "exact": "后查等参",
        "changed": "后查改参",
        "unknown_value": "原值缺失",
        "unseen": "未核到同 Pod 后查页",
    }
    relation = {
        "group_mention": "同组提及",
        "mention": "名称提及",
        "literal": "服务名",
        "qualified": "限定名称",
        "target_pod": "同一 Pod",
        "other_pod": "其他 Pod",
    }
    for run, view in data["runs"].items():
        for r in view["rows"]:
            out.append(
                f"\n{run} #{r['call']} · {r['service']} · 第 {r['visible_from']} 轮见错 · {kind[r['status']]}"
            )
            for p in r["pages"]:
                if not p["same_pod"]:
                    label = "另一 Pod"
                elif p["exact"]:
                    label = "等参"
                elif p["changed"]:
                    label = "已知差异 " + "、".join(p["changed"])
                else:
                    label = "无法确认等参"
                out.append(
                    f"  {phase[p['phase']]} #{p['call']} · 显示 {p['shown']}/{p['available']} 行 · {label}"
                )
            if not r["pages"]:
                out.append("  未核到该服务满足条件的日志页")
            for c in r["claims"]:
                tag = " · 理由含日志字样" if c["mentions_logs"] else ""
                out.append(f"  {c['id']} · {relation[c['relation']]}{tag}")
        for page in view.get("checkout_retries", ()):
            out.extend(_timing(page))
    out.extend(["", "名称和措辞只能帮助查找原报告。无法据此确定作者引用了哪一页，也不能推断排除项有误。"])
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--checkout-pairing",
        action="store_true",
        help="test page-local timing ambiguity on exact checkout retries",
    )
    args = parser.parse_args(argv)
    try:
        data = collect(pairing=args.checkout_pairing)
        print(json.dumps(data, sort_keys=True) if args.json else render(data))
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        IndexError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        parser.exit(2, "Cannot verify the original learning records.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
