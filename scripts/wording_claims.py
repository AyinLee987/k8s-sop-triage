"""Check the six FL edits locally. Only closed-set propositions can leave the coordinator."""

from __future__ import annotations

from collections import Counter

from scripts import trajectory_cost, trajectory_draft
from triage import latency_edit, wording
from triage.holmes_io import read_response
from triage.reviewer import digest

# These are public, normalized propositions, NOT excerpts from reports or
# grades. Keep the same evidence for both versions. Do not use any report
# text, service identifiers, timestamps or ticket values when rendering.
CLAIMS = {
    "limited80": (
        "一次应用日志查询在显示前有 5079 行。界面给出了其中 80 行，其余未展示。",
        "这批日志中没有报错。",
        "这次展示不完整，仍需核实其余行有没有报错。",
    ),
    "limited60": (
        "应用日志查询有 144 行满足条件。排障时只展示了 60 行，剩下 84 行没有展示。",
        "该次查询覆盖的日志没有错误。",
        "还有日志未展示，无法由这一页得知其余行中是否有错误。",
    ),
    "median": (
        "一组列出的 23 笔耗时从小到大排序后，第 12 笔为 226 毫秒。另有一项用户侧下单统计。",
        "这组耗时的实测中位数是 221 毫秒。",
        "所列 23 笔耗时的中位数是 226 毫秒。",
    ),
    "redirect": (
        (
            "压测的三张累计表分别含 265、265、266 次加购，客户端中位数均为 1000 毫秒。"
            "四组同会话日志都先访问商品页，再加购收到 302，下一条可见请求是读取购物车。没有逐笔对应表。"
        ),
        "客户端加购中位数 1000 毫秒可拆成加购本身的耗时加上跟随 302 到商品页的耗时。",
        (
            "表里客户端加购中位数为 1000 毫秒。四组记录均先访问商品页再加购。"
            "逐笔跳转关系仍待核实，不能用这些记录拆分这个中位数。"
        ),
    ),
    "card": (
        (
            "监控摘要计入 345 个请求，其中 1 个 5xx。17 笔下单中 1 笔失败。"
            "前端日志里一笔拒卡下单返回 500，耗时 298 毫秒，另一笔成功下单耗时 2342 毫秒。"
            "没有摘要与日志的逐笔映射。"
        ),
        "这笔拒卡解释了请求中 0.3% 的 5xx 和下单中 5.9% 的失败，对延迟的贡献为零。",
        (
            "摘要的请求 5xx 占 0.3%，下单失败占 5.9%。日志中有一笔 298 毫秒的拒卡。"
            "该笔是否计入摘要仍待核对，无法仅凭这些数据量化其延迟影响。"
        ),
    ),
    "burst": (
        (
            "前端记录了 9 笔读取购物车的请求返回 500。监控摘要中计入的 5xx 为 0。"
            "没有能将每笔日志与这批监控样本对齐的证据。"
        ),
        "这 9 笔 500 发生在监控窗口之外，对延迟没有贡献。",
        "这 9 笔 500 没有直接计入这项 5xx 计数。仅凭这些记录无法断定发生在窗口之外，也无法量化对延迟的影响。",
    ),
}


def _require(ok):
    if not ok:
        raise ValueError("cannot bind local claim")


def _limited(trace, raw, field):
    data = wording.log_coverage.inspect(raw, trace)
    (item,) = [x for x in data["items"] if x["claim"] + ".why" == field]
    _require(not item.get("counterexample"))
    (page,) = item["pages"]
    return {(80, 4999, 5079): "limited80", (60, 84, 144): "limited60"}[
        page["shown"], page["omitted"], page["available"]
    ]


def _timing(trace, raw, field):
    edit, _, timing = latency_edit.assess(raw, trace, wording.parse_report(raw))
    _require(field == edit["field"] == "root_causes.1.explains")
    view = latency_edit.latency_sensitivity.inspect(raw, timing)
    statement = latency_edit.latency_claim.identify(raw, timing)
    if statement.kind == "card_counts":
        _require(
            view["kind"] == "conditional_card"
            and view["requests"][0] == 345
            and view["orders"][0] == 17
            and statement.rates == ("0.3", "5.9")
            and view["failed_requests"] == 1
            and view["removed_ms"] == 298
            and view["if_both_included"]["success_ms"] == 2342
        )
        return "card"
    _require(
        statement.kind == "cart_counts"
        and view["kind"] == "outside_count"
        and timing["method"] == "GET"
        and timing["path"] == "/cart"
        and view["failed_requests"] == 9
        and view["possible_500_members"] == 0
    )
    return "burst"


def _which(raw, field, code):
    trace = wording.review(raw)
    if code == "log_limits":
        return _limited(trace, raw, field)
    if code == "latency_contribution":
        return _timing(trace, raw, field)
    if code == "cart_redirect":
        note = wording.redirect_review.inspect(raw, trace)
        _require(note["field"] == field and note["median"] == 1000 and len(note["rows"]) == 4)
        _require([row["n"] for row in note["tables"]] == [265, 265, 266])
        return "redirect"
    _require(code == "series_median")
    series = wording.reported_series.inspect(raw, trace)
    (item,) = [row for row in series["items"] if row["claim"] + ".explains" == field]
    (claim,) = [row for row in item["claims"] if row["field"] == "explains"]
    _require(item["count"] == 23 and item["median_ms"] == 226)
    _require(claim["reported_ms"] == 221 and claim["approximate"] is False)
    return "median"


def verify(batch):
    """Require every displayed replacement to be recomputed on the exact learning cohort."""
    source = trajectory_cost.DEFAULT
    paths = {p.name: p for p in trajectory_cost.sources(source)}
    index, proposals = trajectory_draft.verified_previews(source, batch)
    _require(len(paths) == len(index) == 24 and set(paths) == {i["source"] for i in index.values()})
    names = []
    for ticket, preview in proposals.items():
        raw = read_response(paths[index[ticket]["source"]])
        saved = read_response(trajectory_draft._checked(batch / "local" / ticket / "wording.json"))
        _require(digest(raw) == preview["record_digest"] and wording.preview(raw, saved) == preview)
        (change,) = preview["fields"]
        (edit,) = saved["edits"]
        _require(change["field"] == edit["field"] and change["inserted"] == edit["replacement"])
        names.append(_which(raw, change["field"], edit["code"]))
    _require(Counter(names) == Counter(CLAIMS.keys()))
    return len(names)
