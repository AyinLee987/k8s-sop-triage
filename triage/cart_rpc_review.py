"""Local call-site evidence for GET /cart failures. No grading, repair, or server attribution."""

from __future__ import annotations

from triage import cart_quote, visible_failures
from triage.trajectory import parse_report

TITLE = "查看购物车的 500 出在哪次调用"
ADVICE = "同一请求可能出现在多页，不能跨页相加。先核对前端版本和实际调用目标，再查服务端是否进入业务方法。"
_CHECK = {
    "cartservice.GetCart": "先查读取购物车的请求。按固定版流程，此次在报价前就已返回。",
    "shippingservice.GetQuote": "核对报价请求到达的地址、服务版本和方法入口。尚不能确定故障发生在哪个服务。",
    "currencyservice.Convert": "固定版前端已拿到报价，随后换算运费时收到错误。先核对这次换汇和币种。",
}


def _group(observation):
    error, done = observation.error_line, observation.completion_line
    if error is None or error >= done:
        return ("unpaired", None, None)
    found = cart_quote.identify(observation.method, observation.path, observation.status, observation.reason)
    if not found:
        return ("unrecognized", None, None)
    return ("caller", found["rpc"], found["code"])


def _groups(observations):
    groups = {}
    for obs in sorted(observations, key=lambda row: row.completion_line):
        if (obs.method, obs.path, obs.status) != ("GET", "/cart", 500):
            continue
        key = _group(obs)
        if key not in groups:
            state, rpc, code = key
            item = {"state": state, "count": 0, "completion_line": obs.completion_line}
            if state != "unpaired":
                item["error_line"] = obs.error_line
            if rpc:
                item.update(rpc=rpc, code=code)
            groups[key] = item
        groups[key]["count"] += 1
    return list(groups.values())


def _frontend_page(params, body):
    """Only after a successful visible_body check on this fetch_pod_logs reply."""
    from triage import log_funnel, log_pages, log_stages
    from triage.log_preview import split_output

    if log_stages._scope(params) != "frontend":
        return None
    counts = log_funnel.visible_totals(params, body)
    if not counts or counts["multiple_containers"]:
        return None
    text, _ = split_output(body.replace("\r\n", "\n").lstrip("\n"))
    if not log_pages._frontend_scope(text, params):
        return None
    return text, counts


def reply(params, body):
    """Return one example per outcome on this validated tool page."""
    if not (page := _frontend_page(params, body)):
        return None
    text, counts = page
    groups = _groups(visible_failures.current_page(text, params))
    if not groups:
        return None
    return {"shown": counts["shown"], "omitted": counts["available"] - counts["shown"], "groups": groups}


def inspect(record, trace):
    """One example per distinct outcome on each page. Do not merge calls or infer unseen rows."""
    if not isinstance(record, dict) or not parse_report(record):
        return None
    pages = []
    for visible, call, shown, omitted, observations in visible_failures._observed_pages(
        record, trace, require_archive=True
    ):
        groups = _groups(observations)
        if groups:
            pages.append(
                {
                    "call": call,
                    "visible_from": visible,
                    "shown": shown,
                    "omitted": omitted,
                    "groups": groups,
                }
            )
    return {"version": 1, "pages": pages} if pages else None


def _burst_groups(record, trace, timing):
    """Recover exactly the completions cited in a local, timed GET /cart failure."""
    from triage import failure_timing

    if (timing["method"], timing["path"], timing["kind"]) != ("GET", "/cart", "http_500_burst"):
        return None
    fact = {**timing["failed"], "kind": timing["kind"], "path": timing["path"]}
    selection = failure_timing._selection(record, trace["events"], fact)
    if selection is None or selection.method != "GET":
        return None
    for _, _, _, _, observations in visible_failures._observed_pages(
        record, trace, require_archive=True, burst=selection
    ):
        groups = _groups(observations)
        if sum(row["count"] for row in groups) == fact["count"]:
            return groups
    return None


def summary(page):
    count = sum(item["count"] for item in page["groups"])
    scope = f"另有 {page['omitted']} 行未展示。" if page["omitted"] else ""
    return f"本页 {page['shown']} 行中有 {count} 笔 GET /cart 返回 500。{scope}"


def description(item):
    if item["state"] == "unpaired":
        return (
            f"{item['count']} 笔未能在本页配到对应的错误行。完成记录示例见第 {item['completion_line']} 行。"
            "只有 500 不能定位失败的调用，先按同一请求核对前端错误行。"
        )
    where = visible_failures.location(item)
    if item["state"] == "unrecognized":
        return f"{item['count']} 笔有成对记录，错误格式无法定位调用。示例见{where}。"
    return f"{item['count']} 笔在调用 {item['rpc']} 时收到 {item['code']}。示例见{where}。{_CHECK[item['rpc']]}"


def markdown(note):
    lines = ["## " + TITLE, "", "以下按 Online Boutique v0.10.3 前端的错误包装顺序核对。", ""]
    for page in note["pages"]:
        lines.append(f"- 调用 #{page['call']}，第 {page['visible_from']} 轮起可见。{summary(page)}")
        lines.extend(f"  - {description(item)}" for item in page["groups"])
    return "\n".join([*lines, "", ADVICE, ""])
