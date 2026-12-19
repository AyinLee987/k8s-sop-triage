"""Build a local walkthrough from the FL learning set or one explicit incident.json. No grades or raw logs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import tool_coach_replay
from scripts.review_worker import validate_trace
from scripts.trajectory_cost import DEFAULT, sources
from triage import (
    cart_exclusion_review,
    cart_rpc_review,
    query_review,
    reply_review,
    table_columns,
    timeline_notes,
    turn_replay,
)
from triage.holmes_io import read_response
from triage.log_window import GUIDE as WINDOW_GUIDE
from triage.log_window import audit
from triage.reviewer import GUIDE
from triage.trajectory import review

TEMPLATE = Path(__file__).with_suffix(".html")
MARKER = "<!--TRACE_DATA-->"


def _coach(raw, row):
    # Only link in-memory candidates to replay coordinates after freezing their
    # visible advice. Keep later parameter matches out of the decision view.
    review_data = tool_coach_replay.review(raw)
    if not row["replay"]["available"] or row["turns"] != review_data["turns"]:
        raise ValueError("cannot align advice")
    fields = ("issued", "call", "turn", "visible_from", "code", "action", "advice")
    row["coach"], row["coach_matches"] = [], {}
    for item in review_data["rows"]:
        event = row["replay"]["events"][item["call"] - 1]
        if any(event[k] != item[k] for k in ("call", "turn", "visible_from")):
            raise ValueError("advice coordinates unavailable")
        display = {key: item[key] for key in fields}
        if item.get("local_only"):
            display["advice"] = "仅本地复查。旧版未下发此提示。" + display["advice"]
        row["coach"].append(display)
        if item["same_request"]:
            row["coach_matches"][str(item["call"])] = item["same_request"]
    if any(item["code"] == "columns" for item in row["coach"]):
        for info in (table_columns.inspect(raw) or {}).get("rows", ()):
            dropped = [
                {"call": later["call"], "count": later["count"], "columns": info["columns"]}
                for later in info["later"] if later["relation"] == "dropped"
            ]
            if dropped:
                row.setdefault("coach_dropped", {})[str(info["call"])] = dropped


def _inputs(src):
    # Keep the pilot cohort fixed. A chat incident is a separate explicit input, never a sibling scan.
    if not isinstance(src, Path) or src.name != "incident.json":
        return sources(src)
    for part in (src, *src.parents):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise ValueError("unexpected linked incident")
    if not src.is_file() or src.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("expected one regular incident file")
    return [src]


def collect(
    src, *, include_audit=False, include_queries=False, include_coach=False,
    include_dispatch=False, include_progress=False, include_metadata=False,
):
    rows = []
    for file in _inputs(src):
        raw = read_response(file)
        if file.name == "incident.json" and (
            not isinstance(raw.get("analysis"), str) or "result" in raw or not raw.get("conversation_history")
        ):
            raise ValueError("expected a chat incident with visible history")
        trace = review(raw)
        validate_trace(trace)
        if not trace.get("turns") or any(
            not e["turn"] or not e["visible_from"] or not e["turn"] < e["visible_from"] <= trace["turns"]
            for e in trace["events"]
        ):
            raise ValueError("trace chronology unavailable")
        # Keep only the fixed vocabulary. The export deliberately identifies the local
        # learning run. Do not include the full report or the anonymous review ticket.
        windows = audit(raw)
        row = {"name": file.stem, **{k: trace[k] for k in ("turns", "events", "state", "findings")}}
        # Local annotations only. Do not silently extend the protocol or grant editing rights.
        row["findings"] = [dict(f) for f in (*row["findings"], *windows["findings"])]
        row["empty"] = timeline_notes.extend(
            raw, trace, row["findings"], include_audit=include_audit, include_queries=include_queries
        )
        # Unlike retrospective checks, this projection never reads an
        # archived status or uses a later result to derive an earlier fact.
        row["replay"] = turn_replay.project(raw, trace)
        if include_coach:
            _coach(raw, row)
        if include_dispatch:
            from scripts import timeline_dispatch

            row["dispatch"] = timeline_dispatch.project(raw, row["replay"])
        if include_progress:
            from scripts import endpoint_progress_replay

            row["progress"] = endpoint_progress_replay.project(raw, row)
        if include_metadata:
            from scripts import timeline_metadata

            row["metadata"] = timeline_metadata.project(raw, row)
        if not include_queries:
            for event in row["replay"].get("events", ()):
                for key in (
                    "query_facts", "endpoint_plan", "endpoint_reply", "log_plan", "log_reply",
                    "cart_reply", "service_reply", "overlap_reply", "cart_exclusion", "cart_retry",
                ):
                    event.pop(key, None)
        if include_queries:
            for event in row["replay"].get("events", ()):
                if plan := event.get("cart_retry"):
                    event["cart_retry"] = {
                        "unpaired": plan["unpaired"],
                        "excluded": plan["excluded"],
                        "advice": cart_exclusion_review.advice(plan),
                        "preview": plan["action"] == "preview",
                    }
                if page := event.get("cart_reply"):
                    event["cart_reply"] = {
                        "summary": cart_rpc_review.summary(page),
                        "details": [cart_rpc_review.description(g) for g in page["groups"]],
                        "caller": any(g["state"] == "caller" for g in page["groups"]),
                    }
            # A returned list and stderr were visible from the original reply. Do not
            # expose later comparisons, derived error categories, or the query itself.
            row["query_facts"] = {
                str(q["call"]): {"count": q["count"], "stderr": q["category"] in query_review.TITLES}
                for q in query_review.assess(raw, trace)
                if "count" in q
            }
        row["window_state"] = windows["state"]
        rows.append(row)
    guide = {**GUIDE, **WINDOW_GUIDE, **timeline_notes.GUIDE}
    if any(item["code"] == "tool_reply" for row in rows for item in row["findings"]):
        guide["tool_reply"] = (reply_review.TITLE, reply_review.ADVICE)
    result = {"runs": rows, "guide": guide, "audit": include_audit}
    if include_progress:
        result["progress"] = True
    if include_metadata:
        result["metadata"] = True
    if include_coach:
        result["coach"] = True
    if include_dispatch:
        result["dispatch"] = True
    if include_queries:
        result["queries"] = True
        guide["query_compare"] = (
            "查询报错后的单参数对照",
            "后续返回了内容。表达式含义和当时的资源状态仍可能不同，不能证明原问题已经查清。",
        )
        for key, title in query_review.TITLES.items():
            guide["query_" + key] = (title, query_review.ADVICE[key])
    return result


def render(data):
    page = TEMPLATE.read_text(encoding="utf-8")
    if any(run["name"] == "incident" for run in data.get("runs", ())):
        page = page.replace("FL 学习集", "告警事件")
    if page.count(MARKER) != 1:
        raise ValueError("invalid timeline template")
    # Include the additional controls only on pages with the corresponding evidence.
    script, draw = "", ""
    if data.get("coach"):
        script = TEMPLATE.with_name("timeline_coach.js").read_text(encoding="utf-8")
        draw = "  coach.draw();\n"
    if data.get("dispatch"):
        script += TEMPLATE.with_name("timeline_dispatch.js").read_text(encoding="utf-8")
        draw += "  dispatchChecks.draw();\n"
    if data.get("progress"):
        script += TEMPLATE.with_name("timeline_fields.js").read_text(encoding="utf-8")
        draw += "  fieldReview.draw();\n"
    if data.get("metadata"):
        script += TEMPLATE.with_name("timeline_metadata.js").read_text(encoding="utf-8")
        draw += "  metadataReview.draw();\n"
    conflicts = data.get("queries") and any(
        event.get(key, {}).get("selector_conflicts")
        for row in data.get("runs", ())
        for event in row.get("replay", {}).get("events", ())
        for key in ("service_reply", "overlap_reply")
    )
    example = ""
    if data.get("queries") and any(
        "error_line" in prior
        for row in data["runs"]
        for event in row["replay"].get("events", ())
        for item in event.get("service_reply", {}).get("differences", ())
        for prior in item["prior_cart_calls"]
    ):
        example = """      if(prior.error_line){
        block.append(node("p", "原页示例与后来的记录冲突。发起查询时仍能核对 #"+prior.call+
          " 第 "+prior.error_line+"、"+prior.completion_line+" 行的 "+prior.rpc+" 报错。"));
        link.textContent="回看当时的原页 · #"+prior.call;
      }
"""
    selectors, show, skip = "", "", ""
    if conflicts:
        selectors = TEMPLATE.with_name("timeline_selectors.js").read_text(encoding="utf-8")
        show = "  selectorConflicts(box,e,page);\n"
        skip = "      if(page.selector_conflicts?.some(group=>group.service===check.service)) continue;\n"
    for slot, content in (
        ("/*COACH_SCRIPT*/\n", script), ("  /*COACH_DRAW*/\n", draw),
        ("/*SELECTOR_SCRIPT*/\n", selectors),
        ("  /*SELECTOR_SERVICE*/\n", show), ("  /*SELECTOR_OVERLAP*/\n", show),
        ("      /*SELECTOR_LINK*/\n", skip), ("      /*CALLER_NOTE*/\n", example),
    ):
        if page.count(slot) != 1:
            raise ValueError("invalid timeline template")
        page = page.replace(slot, content)
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return page.replace(MARKER, payload.replace("<", r"\u003c"))


def build(
    src, out, *, include_audit=False, include_queries=False, include_coach=False,
    include_dispatch=False, include_progress=False, include_metadata=False,
):
    if out.suffix.lower() != ".html":
        raise ValueError("expected an HTML destination")
    data = collect(
        src, include_audit=include_audit, include_queries=include_queries,
        include_coach=include_coach, include_dispatch=include_dispatch, include_progress=include_progress,
        include_metadata=include_metadata,
    )
    html = render(data)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8", newline="\n") as f:
        f.write(html)
    return {
        "runs": len(data["runs"]),
        "turns": sum(t["turns"] for t in data["runs"]),
        "calls": sum(len(t["events"]) for t in data["runs"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?", default=DEFAULT)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--monitor-audit", action="store_true", help="include private retrospective window comparisons"
    )
    parser.add_argument(
        "--query-review", action="store_true", help="include a focused view of query errors and later controls"
    )
    parser.add_argument(
        "--tool-coach", action="store_true", help="show local tool advice at the first eligible decision"
    )
    parser.add_argument(
        "--dispatch-review", action="store_true", help="compare pending requests with their original replies"
    )
    parser.add_argument(
        "--endpoint-progress", action="store_true", help="link visible EndpointSlice fields at each change"
    )
    parser.add_argument(
        "--metadata-progress", action="store_true", help="link earliest metadata path issues to later jq replies"
    )
    args = parser.parse_args()
    try:
        summary = build(
            args.source, args.out, include_audit=args.monitor_audit, include_progress=args.endpoint_progress,
            include_metadata=args.metadata_progress,
            include_queries=args.query_review, include_coach=args.tool_coach, include_dispatch=args.dispatch_review,
        )
        print(json.dumps(summary))
    except (TypeError, ValueError, OSError, RecursionError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        parser.exit(2, f"Could not build timeline ({type(exc).__name__}). Check inputs and use a fresh path.\n")


if __name__ == "__main__":
    main()
