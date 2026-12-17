"""Verify request risks, visible exclusions and archived pages for local review."""

from __future__ import annotations

from collections import Counter

from triage import (
    cart_exclusion,
    log_control,
    log_pages,
    log_stages,
    turn_replay,
)


def audit(raw, trace, *, include_retry=False):
    projection = turn_replay.project(raw, trace)
    args, conflicts = {}, {}
    events = log_pages.reviewed_events(raw, trace, args, allow_abstain=True, conflicts=conflicts)
    if not events or not projection.get("available"):
        return None
    hits = {}
    states = Counter()
    for event in events:
        if event["tool"] != "fetch_pod_logs":
            continue
        i = event["call"]
        params = args.get(i)
        if log_stages._scope(params) != "frontend" or not log_control._identified(
            "boutique", params["pod_name"], "frontend"
        ):
            continue
        if not params["exclude_filter"]:
            states["no_exclusion"] += 1
        elif not cart_exclusion._terms(params):
            states["unsupported"] += 1
        elif risk := cart_exclusion.inspect(params):
            states["risk"] += 1
            hits[i] = {**{key: event[key] for key in ("call", "turn", "visible_from")}, **risk}
        else:
            states["no_error_prefix_overlap"] += 1
    for event, body, footer, _ in log_pages.validated_pages(raw, events, args, ("frontend",)):
        i = event["call"]
        if (
            i not in hits
            or i in conflicts
            or projection["events"][i - 1]["response"] != "verified"
            or not log_pages.archived_output(raw["tool_calls"][i - 1], body, footer, args[i])
        ):
            continue
        if observed := cart_exclusion.reply(args[i], body + footer):
            hits[i]["reply"] = observed
            if include_retry and projection["events"][i - 1].get("cart_reply"):
                from triage import cart_exclusion_retry

                if plan := cart_exclusion_retry.plan(args[i], body + footer):
                    hits[i]["retry"] = plan
    return states, list(hits.values())


def inspect(raw, trace):
    """Require the same gap in the complete review and on the isolated reply."""
    from triage import cart_rpc_review

    cart = cart_rpc_review.inspect(raw, trace)
    if not cart or not (result := audit(raw, trace, include_retry=True)):
        return None
    _, hits = result
    candidates = {(h["call"], h["visible_from"]): h for h in hits if "retry" in h}
    pages = []
    for page in cart["pages"]:
        key = page["call"], page["visible_from"]
        hit = candidates.get(key)
        if not hit:
            continue
        plan = hit["retry"]
        missing = sum(g["count"] for g in page["groups"] if g["state"] == "unpaired")
        if (
            missing != plan["unpaired"]
            or page["shown"] != plan["shown"]
            or page["omitted"] != plan["available"] - plan["shown"]
        ):
            continue
        pages.append(
            {
                "call": page["call"],
                "turn": hit["turn"],
                "visible_from": page["visible_from"],
                "matched": hit["reply"]["counts"]["matched"],
                "other_get_errors": hit["reply"]["other_get_errors"],
                "retry": plan,
            }
        )
    return {"version": 1, "pages": pages} if pages else None


_REVIEW = {
    "other_exclusion": "无法确认只改一个分支就能避开其他排除条件。先核对排除式。",
    "include": "包含条件未能同时解释展示行和两种固定错误文本。先核对包含式。",
    "existing_error": "同页已有同一请求的错误行未能配对。先核对顺序、时钟和状态。",
    "window": "时间窗未固定。先确认起止时间。",
    "display": "无法保证显示上限足够，补查可能挤掉已有行。先保留原页。",
}


def advice(plan):
    if plan["action"] != "preview":
        return "仅复核。" + _REVIEW[plan["reason"]]
    return (
        r"可预览将排除项 `ping` 收窄为 `\bping\b`，保留其他条件。"
        f"同一批输入和时窗下最多 {plan['available']} + {plan['excluded']} = {plan['upper']} 行，"
        f"原上限 {plan['limit']} 足够。重新采集后需重新核算。"
    )


def markdown(note, *, preferred=()):
    lines = ["## 排除探活是否影响购物车排障", ""]
    for page in note["pages"]:
        plan = page["retry"]
        lines.extend(
            [
                (
                    f"- 调用 #{page['call']}，第 {page['turn']} 轮发出，第 {page['visible_from']} 轮起可见。"
                    f"有 {plan['unpaired']} 笔 GET /cart 500 未能在本页配到错误行。"
                ),
                (
                    f"  - 包含条件命中 {page['matched']} 行，排除 {plan['excluded']} 行，"
                    f"时间筛选后剩 {plan['available']} 行，展示 {plan['shown']} 行。"
                    "无法凭行数判断排掉了哪笔请求。"
                ),
            ]
        )
        others = page["other_get_errors"]
        routes = [
            f"{label} {others[key]} 笔"
            for key, label in (("home", "首页"), ("product", "商品详情"))
            if key in others
        ]
        if routes:
            lines.append("  - 同页还有其他 GET 错误（" + "、".join(routes) + "），不能用来配对购物车请求。")
        use_target = (page["call"], page["visible_from"]) in preferred and plan["action"] == "preview"
        next_step = "本轮已列出按请求补查的首选方案。" if use_target else advice(plan)
        lines.append("  - 排除词 `ping` 也匹配 `shipping`。" + next_step)
    lines.extend(
        [
            "",
            (
                "仅作本地核对，未补发请求。探活、错误描述里的独立单词或其他排除条件都可能导致找不到新证据。"
                "仍需按请求配对，才能区分运费报价、运费换汇等调用。"
            ),
            "",
        ]
    )
    return "\n".join(lines)
