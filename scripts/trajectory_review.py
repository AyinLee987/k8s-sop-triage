"""Blind review batches and local, reference-checked reconciliation. No model invocation."""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import tempfile
import uuid
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.review_worker import validate_trace
from triage.holmes_io import outcome_problem, read_response
from triage.reviewer import candidate, digest, markdown, packet, propose
from triage.trajectory import review


def write(path, obj):
    with path.open("x", encoding="utf8", newline="\n") as file:
        if isinstance(obj, str):
            file.write(obj)
        else:
            json.dump(obj, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")


def sources(src):
    if src.is_symlink():
        raise ValueError("use regular files, not symlinks")
    if src.is_dir():
        files = [p for p in src.iterdir() if re.fullmatch(r"FL\d+-r\d+\.json|incident\.json", p.name)]
    else:
        files = [src]
    if not files or any(
        not p.is_file()
        or p.is_symlink()
        or not re.fullmatch(r"FL\d+-r\d+\.json|incident\.json|trace\.json", p.name)
        for p in files
    ):
        raise ValueError("expected a learning directory, FLxx-rN.json, trace.json or incident.json")
    random.SystemRandom().shuffle(files)
    return files


_NOTE_HEADERS = {
    "log_guide": ("按原调用和行号回看日志", "仅定位已留存的正文。每份记录单独编号，首屏为模拟阅读范围。"),
    "log_handoff": ("日志交接与展示范围","每行是一份本地调查。点记录名查看各次查询，不把不同页的日志相加。"),
    "frontend_clock": ("同页请求区间", "仅列举有完整首尾的下单与首页，未改写报告、评分或复核队列。"),
    "endpoint_groups": ("按目标核对 EndpointSlice 查询", "逐项核对原查询的地址、端口号、名称与协议。同一份回包只列一次。"),
    "table_literals": ("表格参数中的字符串 null", "分开核对字段、标签和文本条件。空表单列，不算作首错。"),
    "tool_checks": ("工具错误与补查清单", "每份回包按调查内编号列一次。仅建议核验下一步，不执行查询或改写结论。"),
    "endpoint_edits": ("EndpointSlice 的下一步查询建议", "仅在本地副本中预览。未执行历史请求或候选查询，未改动原始回包。"),
    "endpoints": ("EndpointSlice 的字段核对", "只核对当时返回的字段和查询写法，不推断服务可达性。"),
    "queries": ("Kubernetes 查询的空结果和报错", "按工具实际返回的内容核对。相同范围的后续查询只作对照，不改原始诊断。"),
    "replies": ("工具回包来源待核对", "只显示调查内编号和可见轮次。实际调用方与数据来源仍需核对。"),
    "sensitivity": ("从统计样本中去掉一笔失败请求", "按原摘要和可见日志做条件计算。不能由此认定故障的因果贡献。"),
    "routes": ("第一轮已知的下单计数", "只核对初始消息中可见的路由表或慢下单统计。保留原诊断和评分。"),
    "scope": ("伴随现象与主诉", "只建议分开展示，不更改原始根因、复核权限或判分。"),
    "timing": ("失败请求是否影响下单延迟", "按请求核对耗时，建议措辞只供审阅，原始报告和评分保持不变。"),
    "population": ("日志与监控是否覆盖同一批请求", "累计去重并保守估算，扩大查询范围本身不算诊断错误。"),
    "cross": ("慢请求与下单的交叉核对", "按本次采集的私有统计核对全称判断，未改写诊断。"),
    "window": ("监控起点前的耗时", "私有汇总，仅按两种时钟假设复核已计入的请求。未改变原样本或评分。"),
    "sample": ("监控样本与可见日志逐笔核对", "仅使用本次排查最终采集的数据，不增加查询，不保存请求标识。"),
    "catalog": ("商品推荐调用关系核对", "以下为本地源码对照。未改写原报告或历史评分。"),
    "recommendation": ("推荐列表与页面完成之间的等待", "按页核对可能的等待区间。含缺失和时钟偏差假设，不自动修改归因或判分。"),
    "clocks": ("最终报告的时间引用", "逐处对照可见日志。只列时间和事件类型候选，请按请求核实，不能仅据时刻认定同一次调用。"),
    "payment": ("支付时间与时钟偏差", "只使用可见订单和支付日志。页面按查询分别计算，未校准生产时钟或改变原判分。"),
    "currency": ("首页与下单等待的时间核对", "按同页请求检查时间重叠。跨服务时点仅供比较，原始结论和评分保留。"),
    "counts": ("路由统计与查询口径", "对照前端日志的匹配数、时间筛选后行数与实际展示量。原文、评分和根因均保留。"),
    "redirect": ("加购后的请求顺序", "仅对照调查中已展示的前端日志和压测表，跳转关系仍待核实。"),
    "locust": ("压测端与前端的请求统计", "仅核对调查时可见的累计表。查询范围、任务路径和时钟假设均需另行核实。"),
    "followup": ("购物车报错后的下单活动", "只用调查时可见的前端日志核对后续请求。按轨迹分别计算，同一会话不代表同一次购买。"),
    "focus": ("主诉和伴随故障分开核对", "只单列一处解释。保留全部根因、原判分和复核权限。"),
    "cart_preflight": ("购物车补查预检", "只核对当时能否提出第一次读取。额外次数按不同的服务假设分别估计。"),
    "cart_service_path": ("购物车下游服务核对", "每份调查只记录第一次能确定单个下游服务的时点。未重发查询或改动评分。"),
    "cart_decisions": ("购物车日志补查与服务核对", "只比较紧接着的单次补查，不重发查询或修改评分。"),
    "cart_retry": ("购物车日志补查条件", "只核对已验证的单页证据。不同页面可能重复，不能加总。"),
    "cart_rpc": ("查看购物车时的调用错误", "只按同一页面内的请求配对。不同页面可能重复，不能加总。"),
    "cart": ("加购耗时的证据范围", "仅核对可见日志能否支持加购耗时的说法，不改写原报告或历史评分。"),
    "assertions": ("前端日志断言", "只核对可见业务请求。无反例与证据不足分开记录。"),
    "arguments": (
        "日志工具为什么报缺少命名空间",
        "仅对照请求格式和同一 Pod 的后续查询。未重发请求或改写诊断。",
    ),
    "status": ("检索 500 时命中了哪些字段", "复核已显示的行。字段限定只是一项可选建议，不自动重查。"),
    "stages": ("空日志的筛选过程", "只分析有完整查询统计的空页。空结果无法证明 Pod 没有输出。"),
    "coverage": ("排除服务时的日志覆盖范围", "只核对具体查询的显示范围，不推断其他日志是否有错。"),
    "wording": ("局部文字修订草稿", "仅列替换位置和依据，原文对照由本地预览命令单独生成。"),
    "series": ("下单耗时中位数复核", "只复算报告自身列出的数字，不判断原始请求是否配对正确。"),
    "cfs_bound": ("CPU 限流与请求等待时间", "按可见回包复核正文推断，保留原诊断和弃权状态。"),
    "log_size": ("日志结果超过返回上限", "仅记录已核对的失败回包，不推测未见的日志内容。"),
    "syntax": ("可核对的标点修正", "下列报告未通过原始格式验证，仅在内存中验证修正建议。"),
}


def _route_conflict(raw, result):
    # Missing private data is neutral. A rejected comparison must not silently
    # become a public-only decision when the private matrix is withheld.
    return bool(raw.get("route_counts")) and result.get("reason") in (
        "measurement",
        "invalid",
        "ambiguous",
        "trace",
    )


def _local_review(
    raw, trace, folder, source, groups, sample=None, sample_dir=None, *, tool_checks=False, query_arguments=False,
    frontend_clock=False, log_handoff=False, cart_followup=False, log_guide=False, overview=False,
    tool_note="", publication=False,
):
    """Keep diagnostics outside the anonymous packet and the baseline decision."""
    from triage import latency_sensitivity, review_notes, route_review, wording

    sections = [markdown(trace)]

    def add(kind, data, render, *, summarize=True):
        if not data:
            return
        write(folder / f"{kind}.json", data)
        text = render(data)
        if kind == "locust":
            from triage import locust_claim

            if refs := locust_claim.references(raw, trace, data):
                text += "\n" + locust_claim.markdown(refs)
        sections.append(text)
        if summarize:
            groups[kind][source] = (folder.name, data if kind in ("clocks", "log_handoff") else text)

    if tool_checks:
        from triage import endpoint_groups, table_literals, tool_checklist

        checklist = tool_checklist.inspect(raw, query_arguments=query_arguments)
        if checklist["rows"] or query_arguments:
            # Keep empty and abstained reviews visible locally without indexing them as hits.
            matches = bool(checklist["rows"] or checklist.get("query_arguments", {}).get("rows"))
            add("tool_checks", checklist, tool_checklist.markdown, summarize=matches)
        if any(row["code"] in ("jq_index", "jq_iterate") for row in checklist["rows"]):
            add("endpoint_groups", endpoint_groups.local_review(raw, checklist), endpoint_groups.markdown)
        add("table_literals", table_literals.inspect(raw), table_literals.markdown)

    notes = review_notes.collect(raw, trace)
    if log_guide:
        from triage import log_guide as guide

        add("log_guide", guide.inspect(raw), lambda note: guide.instructions(note, folder.name))
    if log_handoff:
        from triage import log_handoff as handoff

        add("log_handoff", handoff.inspect(raw, trace), handoff.markdown)
    if frontend_clock:
        from triage import frontend_clock as http_clock

        add("frontend_clock", http_clock.note(raw, notes["currency"]), http_clock.markdown)
    result = None
    if sample is not None or sample_dir is not None:
        from triage import sample_match

        result = (
            sample_match.restore(sample_dir, raw)
            if sample_dir is not None
            else sample_match.diagnose(raw, sample)
        )
    conflict = result is not None and _route_conflict(raw, result)
    if not conflict:
        add("routes", route_review.inspect(raw, trace), route_review.markdown)
    matrix = cross = None
    for name, note in notes.items():
        if note:
            summarize = name != "scope" or bool(note["separate"] or note.get("qualified"))
            add(name, note, review_notes.RENDER[name], summarize=summarize)
    preferred = set()
    if cart_followup:
        from triage import cart_decision_review as decisions
        from triage import cart_preflight_note, cart_service_path

        note = decisions.inspect(raw, trace)
        if note:
            add("cart_preflight", cart_preflight_note.inspect(raw, trace), cart_preflight_note.markdown)
        add("cart_decisions", note, decisions.markdown)
        preferred = decisions.preferred(note)
        add("cart_service_path", cart_service_path.inspect(raw, trace), cart_service_path.markdown)
    if notes["cart_rpc"]:
        from triage import cart_exclusion_review

        add(
            "cart_retry", cart_exclusion_review.inspect(raw, trace),
            lambda entry: cart_exclusion_review.markdown(entry, preferred=preferred),
        )
    if not conflict:
        add("sensitivity", latency_sensitivity.inspect(raw, notes["timing"]), latency_sensitivity.markdown)
    if result is not None:
        from triage import checkout_cross

        add("sample", result, sample_match.markdown)
        if conflict:
            sections.append("本次采集核对未通过，暂停依据初始统计判断或修订下单结论。\n")
        elif "matrix" in result:
            from triage import window_note

            timed = sample_match.window_report(raw, result, sample=sample, directory=sample_dir)
            add("window", timed, window_note.markdown)
            matrix = result["matrix"]
            cross = checkout_cross.inspect(raw, trace, matrix)
            add("cross", cross, checkout_cross.markdown)
    draft = wording.plan(
        raw, trace, notes["series"], notes["coverage"], cross, matrix=matrix, route_conflict=conflict
    )
    add("wording", draft, wording.markdown)
    if not conflict and draft and any(e["code"] == "latency_contribution" for e in draft["edits"]):
        from triage import claim_focus

        view = claim_focus.project(raw)
        if view["state"] == "separated":
            add("focus", view, claim_focus.markdown)
    write(folder / "review.md", "\n".join(sections))
    if overview:
        from triage import incident_overview

        alert_note = ""
        if publication and not conflict and sample is not None and raw.get("alerts"):
            from scripts.alert_receiver import build_prompt
            from triage import alert_latency

            alert_note = alert_latency.markdown(alert_latency.inspect(raw, trace, sample, result, build_prompt))
        page = incident_overview.markdown(
            raw, trace, draft, notes, ticket=folder.name, matrix=matrix, conflict=conflict, tool_note=tool_note,
            saved_sample=result is not None and result.get("saved") is True, alert_note=alert_note,
        )
        write(folder.parent / "overview.md", page)
    return digest(result) if conflict else None


def _note_indexes(private, groups, *, query_arguments=False):
    for kind, entries in groups.items():
        if not entries:
            continue
        title, intro = _NOTE_HEADERS[kind]
        notes = [f"# {title}", "", intro, ""]
        if kind in ("clocks", "log_handoff"):
            if kind == "clocks":
                from triage.clock_evidence import batch
            else:
                from triage.log_handoff import batch

            notes.append(batch(entries))
            write(private / f"{kind}.md", "\n".join(notes))
            continue
        for name, (ticket, text) in sorted(entries.items()):
            if kind == "tool_checks" and query_arguments:
                text = re.sub(r"^(##+ )", r"#\1", text, flags=re.MULTILINE)
            else:
                text = re.sub("^## ", "### ", text)
            notes.extend([f"## [{name}]({ticket}/review.md)", "", text])
        write(private / f"{kind}.md", "\n".join(notes))


def prepare(
    src, out, *, sample=None, sample_dir=None, tool_checks=False, query_arguments=False, review_queue=False,
    frontend_clock=False, log_handoff=False, cart_followup=False, log_guide=False, _publication=False,
):
    if type(cart_followup) is not bool:
        raise TypeError("expected cart_followup flag")
    if type(log_guide) is not bool:
        raise TypeError("expected log_guide flag")
    if type(log_handoff) is not bool:
        raise TypeError("expected log_handoff flag")
    if type(frontend_clock) is not bool:
        raise TypeError("expected frontend_clock flag")
    if type(review_queue) is not bool:
        raise TypeError("expected review_queue flag")
    if type(tool_checks) is not bool:
        raise TypeError("expected tool_checks flag")
    if type(query_arguments) is not bool:
        raise TypeError("expected query_arguments flag")
    if query_arguments and not tool_checks:
        raise ValueError("query_arguments requires tool_checks")
    files = sources(src)
    if review_queue or len(files) == 1:
        from scripts import review_queue as queue

        entries = []
    if sample is not None and (src.is_dir() or sample_dir is not None):
        raise ValueError("an in-memory monitor sample belongs to one investigation")
    out.mkdir(parents=True, exist_ok=False)
    share, private = out / "packets", out / "local"
    share.mkdir()
    private.mkdir()
    index, totals, flags = {}, Counter(), Counter()
    groups = {
        kind: {} for kind in _NOTE_HEADERS
        if (kind not in ("tool_checks", "table_literals", "endpoint_groups") or tool_checks)
        and (kind != "frontend_clock" or frontend_clock)
        and (kind != "log_guide" or log_guide)
        and (kind != "log_handoff" or log_handoff)
        and (kind not in ("cart_decisions", "cart_service_path", "cart_preflight") or cart_followup)
    }
    for f in files:
        ticket = uuid.uuid4().hex
        raw = read_response(f)
        trace = review(raw)
        validate_trace(trace)
        task = packet(trace, ticket)
        folder = private / ticket
        folder.mkdir()
        write(share / f"{ticket}.json", task)
        tool_note = ""
        if review_queue or len(files) == 1:
            entry = queue.local_entry(raw)
            if review_queue:
                entries.append({"source": f.name, "ticket": ticket, **entry})
            if len(files) == 1:
                from scripts import incident_drift

                tool_note = incident_drift.overview(raw, entry, queue.first_visible(entry))
        conflict_digest = _local_review(
            raw, trace, folder, f.name, groups, sample, sample_dir,
            tool_checks=tool_checks, query_arguments=query_arguments, frontend_clock=frontend_clock,
            log_handoff=log_handoff, cart_followup=cart_followup, log_guide=log_guide,
            overview=len(files) == 1, tool_note=tool_note, publication=_publication,
        )
        reply = propose(task)
        write(folder / "baseline.json", reply)
        write(folder / "candidate.json", candidate(raw, task, reply))
        totals[trace["state"]] += 1
        flags.update(x["code"] for x in trace["findings"])
        index[ticket] = {
            "source": f.name,
            "record_digest": digest(raw),
            "digest": task["digest"],
            "state": trace["state"],
            "baseline_edits": len(reply["edits"]),
        }
        if conflict_digest:
            index[ticket]["route_conflict_digest"] = conflict_digest
        # Optional CLI annotations can change the local pages, never the reconciliation index.
        if _publication and len(files) == 1 and f.name == "incident.json":
            from triage.incident_receipt import pages_digest

            index[ticket]["pages_digest"] = pages_digest(private, ticket, index[ticket])
    if review_queue:
        plan = queue.build(entries)
        write(private / "queue.json", plan)
        write(private / "queue.md", queue.markdown(plan))
    _note_indexes(private, groups, query_arguments=query_arguments)
    write(private / "index.json", index)
    summary = {
        "runs": len(index),
        "states": dict(totals),
        "findings": dict(flags),
        "baseline_edits": sum(entry["baseline_edits"] for entry in index.values()),
        **{
            f"{kind}_notes": len(entries)
            for kind, entries in groups.items()
            if entries or kind not in (
                "routes", "sensitivity", "replies", "queries", "window", "cart_rpc", "focus", "cart_retry",
                "table_literals", "endpoint_groups", "cfs_bound", "log_size",
            )
        },
    }
    write(private / "summary.json", summary)
    return summary


def reconcile(src, batch, replies, out):
    """Only accept answers to this batch. The reviewer never receives local/index.json."""
    index = read_response(batch / "local" / "index.json")
    files = {p.name: p for p in sources(src)}
    paths = list(replies.iterdir())
    if not paths:
        raise ValueError("empty reply directory")
    out.mkdir(parents=True, exist_ok=False)
    results = {}
    for path in paths:
        ticket = path.stem
        if (
            path.is_symlink()
            or not path.is_file()
            or not re.fullmatch(r"[a-f0-9]{32}\.json", path.name)
            or ticket not in index
            or path.stat().st_size > 128000
        ):
            raise ValueError("invalid reply file")
        entry = index[ticket]
        source = files.get(entry["source"])
        if not source:
            raise ValueError("source missing")
        raw = read_response(source)
        task = packet(review(raw), ticket)
        if digest(raw) != entry["record_digest"] or task["digest"] != entry["digest"]:
            raise ValueError("stale source or changed screening rules")
        results[ticket] = candidate(raw, task, read_response(path))
    for ticket, result in results.items():
        write(out / f"{ticket}.json", result)
    summary = {
        "runs": len(index),
        "received": len(results),
        "missing": len(index) - len(results),
        "proposed": sum(v["state"] == "proposed" for v in results.values()),
    }
    write(out / "summary.json", summary)
    return summary


def publish_incident(folder, *, sample=None):
    """Publish one complete, local bundle at most once. No remote calls or cluster access."""
    dest = folder / "review"
    if dest.is_symlink():
        raise ValueError("unexpected review link")
    if dest.exists():
        if not (dest / "local" / "summary.json").is_file():
            raise ValueError("incomplete destination")
        return "exists"
    incident = folder / "incident.json"
    if incident.is_symlink() or not incident.is_file():
        raise ValueError("missing incident")
    record = read_response(incident)
    if record.get("record_only") or outcome_problem(record) or not record.get("finished_at"):
        return "skipped"
    with tempfile.TemporaryDirectory(dir=folder, prefix=".review-") as tmp:
        staged = Path(tmp) / "batch"
        prepare(incident, staged, sample=sample, _publication=True)
        try:
            staged.rename(dest)
        except OSError:
            if not dest.is_symlink() and (dest / "local" / "summary.json").is_file():
                return "exists"
            raise
    return "published"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="new directory")
    parser.add_argument("--sample-dir", type=Path, help="include previously saved local poll summaries")
    parser.add_argument("--tool-checks", action="store_true", help="include a private tool error checklist")
    parser.add_argument("--query-arguments", action="store_true", help="also review missing JSON quotes locally")
    parser.add_argument("--cart-followup", action="store_true", help="review cart log follow-ups and downstream Service and EndpointSlice evidence locally")
    parser.add_argument("--log-guide", action="store_true", help="index selected log locations locally")
    parser.add_argument("--log-handoff", action="store_true", help="include verified log display counts locally")
    parser.add_argument("--frontend-clock", action="store_true", help="compare same-page HTTP requests locally")
    parser.add_argument("--review-queue", action="store_true", help="prioritize syntax and tool checks locally")
    parser.add_argument("--batch", type=Path, help="original batch when processing reviewer replies")
    parser.add_argument("--replies", type=Path, help="directory with one <ticket>.json per received answer")
    args = parser.parse_args(argv)
    if args.query_arguments and not args.tool_checks:
        parser.error("--query-arguments requires --tool-checks")
    if args.cart_followup and args.batch:
        parser.error("--cart-followup is only used when preparing local notes")
    if args.log_guide and args.batch:
        parser.error("--log-guide is only used when preparing local notes")
    if args.log_handoff and args.batch:
        parser.error("--log-handoff is only used when preparing local notes")
    if args.frontend_clock and args.batch:
        parser.error("--frontend-clock is only used when preparing local notes")
    if args.review_queue and args.batch:
        parser.error("--review-queue is only used when preparing local notes")
    if args.tool_checks and args.batch:
        parser.error("--tool-checks is only used when preparing local notes")
    if args.sample_dir is not None and args.batch:
        parser.error("--sample-dir is only used when preparing local notes")
    if bool(args.batch) != bool(args.replies):
        parser.error("--batch and --replies must be supplied together")
    try:
        if args.batch:
            summary = reconcile(args.source, args.batch, args.replies, args.out)
        else:
            summary = prepare(
                args.source, args.out, sample_dir=args.sample_dir,
                tool_checks=args.tool_checks, query_arguments=args.query_arguments,
                cart_followup=args.cart_followup, log_guide=args.log_guide,
                review_queue=args.review_queue, frontend_clock=args.frontend_clock, log_handoff=args.log_handoff,
            )
    except (ValueError, TypeError, OSError, RecursionError) as error:
        parser.exit(
            2, f"Review not completed ({type(error).__name__}). Check inputs and use a fresh output path.\n"
        )
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
