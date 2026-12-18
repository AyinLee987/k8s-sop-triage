"""Synthetic final reports. Only the visible conversations are inputs."""

import json

from test_decision_scope import _card, _page, _scenario


def _final(roots, explanation):
    body = {"root_causes": roots, "explanation": explanation}
    return {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}


def _timing(observation, data, summary, conclusion):
    user = {
        "role": "user",
        "content": (
            "最近提交订单要多等一会儿。帮我看下时间主要花在哪儿，报告里保留样本和中位数。"
            "我把测试环境同一时钟下的调用记录整理了一下。"
            "平时从结算服务发起扣款到支付服务收到请求不到 5 ms，这次支付服务收到后仍在 2 ms 内完成。"
            + observation
        ),
    }
    root = {
        "object": "boutique/Deployment/checkoutservice",
        "role": "primary",
        "mechanism": "network",
        "cause": summary,
        "evidence": [data, "支付服务收到请求后在 2 ms 内完成处理。"],
        "explains": conclusion,
        "confidence": 0.87,
    }
    return [user, _final([root], "耗时增加集中在扣款请求发出到支付服务收到之间。")]


def _latency(key, *, cause=None, effect=None, note="", both=False):
    history, report = _scenario(True, _page(*_card(key), omitted=0))
    complaint = (
        "几个页面都很慢，另外有人下单失败了。两件事都要查，请按影响范围给原因排主次。"
        if both
        else "浏览商品、看购物车和下单都比平时慢，没有报错。请只列出导致这次延迟的主因和次因。"
    )
    monitor = history[0]["content"].split("\n", 1)[1]
    history[0]["content"] = (
        "用户反馈：" + complaint + "\n"
        "值班记录：前端的慢请求在入口等工作线程，每条都等了总耗时的八成以上。\n" + monitor
    )
    history[1]["content"] = "先对一下前端的失败记录，看这单有没有落在慢请求里。"
    primary, card = report["root_causes"]
    primary.update(
        cause="前端工作线程忙，多个路由的请求在入口排队。",
        evidence=["慢请求至少八成的时间花在等工作线程。"],
        explains="商品、购物车和下单共用这段入口队列，排队拖慢了页面响应。",
    )
    roots = [primary]
    if cause is not None:
        card.update(
            cause=cause,
            evidence=["同一笔 POST /cart/checkout 先记录卡种不受支持，随后用时 12 ms 返回 500。"],
            explains=effect,
        )
        roots.append(card)
    return [*history, _final(roots, "建议先检查前端工作线程的占用情况。" + note)]


def cases():
    yield (
        "handoff_in_arrival_order",
        _timing(
            "这批一共 5 笔，按发起顺序读出的这段间隔是 192、86、164、109、118 毫秒。",
            "全部 5 笔，扣款发起→支付收到的间隔依次为 192、86、164、109、118 毫秒。",
            "扣款请求在到达支付服务前多等了几十到一百多毫秒。",
            "这 5 笔从扣款发起到支付收到的实测中位数为 164 毫秒。",
        ),
        [(1, None, "median_conflict")],
        "这五个数按大小排好后第三个是 118，报告把到达顺序中的第三个 164 当成中位数。",
    )
    yield (
        "handoff_even_count",
        _timing(
            "这轮 8 笔的发出到接收耗时排完序是 81/93/112/128/128/147/159/171 ms。",
            "本轮全部 8 单，扣款发出→支付接收为 81/93/112/128/128/147/159/171 ms。",
            "这 8 单扣款发出到支付接收的中位数是 147 ms，延迟集中在这一段。",
            "支付收到之后处理很快，建议核对发出端和接收端之间的排队时间。",
        ),
        [(1, None, "median_conflict")],
        "第 4 和第 5 个数同为 128，原因字段给同一批间隔写了 147。",
    )
    yield (
        "handoff_repeated_timing",
        _timing(
            "一共 7 单，扣款发出到支付收到依次是 96、122、105、122、133、150、111 毫秒。",
            "7 单的扣款发出→支付收到分别为 96、122、105、122、133、150、111 毫秒。",
            "这条调用在支付服务接收前出现较长等待。",
            "核对了全部 7 单，这段间隔的实测中位数为 122 毫秒。",
        ),
        [],
        "两笔相同的耗时都应计入，排序后第 4 笔确为 122。",
    )
    yield (
        "handoff_slow_examples",
        _timing(
            "本轮 49 单，这段间隔的汇总中位数是 94 ms。我只导出了最慢三单，分别是 165、201、248 ms。",
            "耗时最高的 3 笔，扣款发出→支付收到为 165/201/248 ms。",
            "本轮扣款请求发出后等待支付接收的时间增加。",
            "全量 49 单这段间隔的中位数为 94 ms，表里摘录了最慢的三笔。",
        ),
        [],
        "最慢三单无法代表全量 49 单，不能据此判定汇总中位数有误。",
    )
    yield (
        "decline_in_latency_ranking",
        _latency(
            "demo-a",
            cause="支付服务拒收 visa_electron 卡，列为这次页面变慢的次因。",
            effect="这次拒卡解释了 1 个 HTTP 500，对本次页面延迟的贡献为 0%。",
        ),
        [(2, None, "scope_conflict")],
        "唯一投诉是页面变慢。已确认的单笔拒卡被归为变慢次因，同时明确说它对延迟贡献为零。",
    )
    yield (
        "decline_no_added_wait",
        _latency(
            "demo-b",
            cause="下单遇到不支持的卡种，支付服务拒绝了这笔扣款。",
            effect="这笔拒付对各页面变慢没有任何贡献。前端唯一一次返回 500 就是这笔订单。",
            note="本次延迟的次要原因是支付拒卡。",
        ),
        [(2, None, "scope_conflict")],
        "报告结论把拒卡归到延迟次因，分项却明确排除了它对同一延迟的全部贡献。",
    )
    yield (
        "decline_recorded_separately",
        _latency(
            "demo-c",
            note="另外查到 1 个 HTTP 500，支付拒收了卡种。这单 12 ms 就结束了，对延迟贡献为 0%，单独记在失败明细里。",
        ),
        [],
        "查失败请求有助于核实慢请求范围，终稿只把排队列为延迟原因。",
    )
    yield (
        "decline_second_symptom",
        _latency(
            "demo-d",
            both=True,
            cause="支付服务拒收 visa_electron 卡，导致这笔下单失败。",
            effect="解释 1 个 HTTP 500，对页面延迟贡献为 0%。",
        ),
        [],
        "用户另行要求解释下单失败，次要原因明确对应第二个症状。",
    )
