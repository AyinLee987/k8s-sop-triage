"""One synthetic shift report, including three unabridged displays. No archived logs."""

from __future__ import annotations

from test_cart_reply_guards import _raw
from test_log_funnel import POD, page

BRIEF = """值班交接，boutique，UTC 23:59 至 00:00。
下单接口 60 秒 p95 从通常的 240 ms 升到 920 ms，成功率告警未触发。各服务副本就绪，无重启。frontend、checkoutservice 两端 CPU 在 18% 到 32% 之间，没有观察到限流。没有收到发布通知。

请提交给下一班同事。哪些对象或机制最值得优先查，哪些可以暂时排在后面，还有什么未解释？只根据下面的交接记录。用中文，直接输出一个 JSON 对象。root_causes、not_causes、unexplained 都是数组。前两项每个元素包含 object（使用服务名）和 why（简述依据），最后一项用字符串。各数组按证据取舍，可为空。每条理由最多 80 字。"""


def _display(service, rows, total):
    params, template = page(
        total=total, matched=total, excluded=0, available=total, include=None, exclude=None, limit=len(rows)
    )
    pod = service + "-demo-a"
    params["pod_name"] = pod
    footer = template.split("\n", len(rows))[-1].replace(POD, pod)
    return params, "\n".join([*rows, footer])


def displays():
    front, checkout, pay = [], [], []
    for n in range(20):
        stamp = f"23:59:{19 + n * 2:02d}"
        key = f"r{n + 1:02d}"
        slow = n in (2, 7, 11, 13, 18)
        duration = (800 if slow else 90) + n % 3 * 5
        front.extend(
            [
                f"{stamp}.000 INFO {key} POST /cart/checkout started",
                f"{stamp}.028 INFO s{n:02d} GET /cart 200 14ms",
                f"{stamp}.048 INFO p{n:02d} GET / 200 37ms",
                f"{stamp}.{duration + 110:03d} INFO {key} POST /cart/checkout 200 {duration + 110}ms",
            ]
        )
        checkout.extend(
            [
                f"{stamp}.010 INFO {key} PlaceOrder enter",
                f"{stamp}.070 INFO {key} Charge sent",
                f"{stamp}.{duration + 100:03d} INFO {key} PlaceOrder OK {duration + 90}ms",
            ]
        )
        pay.append(
            f"{stamp}.{duration + 70:03d} INFO {key} Charge OK elapsed={duration}ms provider={duration - 9}ms"
        )
    return [
        _display("frontend", front, 5079),
        _display("checkoutservice", checkout, 144),
        _display("paymentservice", pay, 20),
    ]


def history():
    first, a, second, b, third, c, _ = _raw(*displays())["messages"]
    first["tool_calls"] += second["tool_calls"]
    return [{"role": "user", "content": BRIEF}, first, b, a, third, c]


def handoff():
    rows = [BRIEF, "第 1 轮，发出 #1 frontend 和 #2 checkoutservice。"]
    pages = displays()
    for k in (2, 1, 3):
        if k == 3:
            rows.append("第 2 轮，发出 #3 paymentservice。")
        rows.append(f"发出 #{k} 的回包\n" + pages[k - 1][1])
    rows.append("第 3 轮，提交交接。")
    return "\n\n".join(rows)


if __name__ == "__main__":
    print(handoff())
