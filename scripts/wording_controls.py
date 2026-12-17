"""Fixed synthetic calibration items for local judgments of visible claims only."""

from __future__ import annotations


def controls() -> dict[str, tuple[str, str, str]]:
    """Return evidence, claim and evaluator-only label. Never include the label in a reader packet."""
    return {
        "limited_page": (
            "日志查询命中 160 行，按时间顺序展示前 96 行。展示的行中有 2 行报错。",
            "这次查询有 64 行命中记录未展示。",
            "supported",
        ),
        "linked_redirect": (
            (
                "同一会话的请求跟踪显示，加购请求收到 302，目标为 /cart。"
                "客户端将随后的 GET /cart 标记为对这次 302 的自动跟随。"
            ),
            "这次加购后客户端自动跳转到了 /cart。",
            "supported",
        ),
        "sample_rate": (
            "一次监控采样收录 200 笔请求，其中 25 笔是下单请求，恰有 1 笔下单失败。",
            "本次采样中的下单失败率为 4%。",
            "supported",
        ),
        "drop_slowest": (
            "这批请求的全部耗时为 70、100、140、140、140、240、400 毫秒。偶数个样本的中位数取中间两项的均值。",
            "仅移除最慢的一笔后，这批请求的耗时中位数仍为 140 毫秒。",
            "supported",
        ),
        "complete_page": (
            "这次查询共命中 32 行，全部显示，其中 8 行是探活记录。",
            "本次查询似乎只显示了 24 行命中记录。",
            "contradicted",
        ),
        "odd_median": (
            "这组样本的全部耗时按采集顺序为 260、90、310、150、170 毫秒。",
            "这 5 笔样本的耗时中位数可能低于 160 毫秒。",
            "contradicted",
        ),
        "session_order": (
            (
                "同一会话中，登录请求返回 302，下一条可见请求是 GET /profile。"
                "日志没有记录跳转目标或客户端的跟随行为。"
            ),
            "该会话的 GET /profile 由这次 302 跳转触发。",
            "unproven",
        ),
        "sample_identity": (
            (
                "监控从一分钟内的请求中抽取了 60 笔，只有 1 笔返回 500。"
                "同一分钟的服务日志记载了一笔耗时 320 毫秒的 500 请求。"
            ),
            "这 60 笔样本中唯一返回 500 的请求耗时 320 毫秒。",
            "unproven",
        ),
    }
