"""A fixed contrast set. Run this script against either checkout from its repository root."""

from __future__ import annotations

import json
import sys
from itertools import product
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_cart_scope import note


def cases():
    yield (
        "observed_pattern",
        [
            "AddItem 已有入口，GetCart 慢 300ms",
            "GetCart 慢 300ms，AddItem 耗时尚不清楚",
            "加购次数为 3 次，GET /cart 耗时 300ms",
            "AddItem 只看到入口，GetCart 约 300ms",
            "未能证明 AddItem 慢了 300ms",
        ],
    )
    writes = ["AddItem", "AddItemAsync", "加购"]
    durations = ["300ms", "280–340ms", "215 毫秒"]
    others = ["GetCart", "EmptyCart", "GET /cart", "POST /cart/checkout", "下单"]
    yield (
        "neighbour",
        [
            f"{a}出现入口，{b}耗时 {d}" if direct else f"{b}耗时 {d}，{a}已有入口"
            for a, b, d, direct in product(writes, others, durations, [True, False])
        ],
    )
    yield (
        "uncertain",
        [
            f"{prefix}{a}慢了 {d}"
            for prefix, a, d in product(
                ["未能证明", "尚无证据表明", "不能确定", "待查", "如果", "推测", "无法确认", "并非"],
                writes,
                durations,
            )
        ],
    )
    yield (
        "direct",
        [
            f"{a} {verb} {d}"
            for a, verb, d in product(writes, ["慢了", "耗时", "增加约", "稳定多出约"], durations)
        ],
    )
    yield (
        "group",
        [
            f"每个购物车调用（GetCart、EmptyCart，含 {a}）{verb} {d}"
            for a, verb, d in product(writes, ["均增加约", "稳定多出约", "耗时"], durations)
        ],
    )
    # Additional genuine claims kept separate to make lost coverage visible.
    yield (
        "other_positive",
        [
            "AddItem 要花足足 300ms",
            "加购相较于原先慢了 300ms",
            "每笔 AddItem 相比基线多花了约 300ms",
            "加购从 10ms 变为 300ms",
            "AddItem 平均处理时长为 300ms",
            "多出的 300ms 都花在加购",
        ],
    )

    yield (
        "transition",
        [
            f"{a}耗时从 5ms {action} {d}"
            for a, action, d in product(writes, ["升至", "变为", "增加到"], durations[::2])
        ],
    )
    yield "allocated", [f"额外的 {d} 全部用在{a}" for a, d in product(writes, durations[::2])]
    yield (
        "unbound",
        [
            template.format(a=a, b=b)
            for a, b, template in product(
                writes,
                others,
                [
                    "多出的 300ms 都花在{a}后的{b}",
                    "额外的 300ms 用在{b}，{a}有入口",
                    "{a}从 10ms 变为 300ms 的是{b}",
                    "{a}发生后{b}耗时从 10ms 变为 300ms",
                    "多出的 300ms 花在{a}和{b}两处",
                    "{a}耗时从 10ms 升至 300ms 的说法被撤回，实际为{b}",
                ],
            )
        ],
    )


def collect():
    return {
        key: {"cases": len(group), "alerts": sum(note(reason=s) is not None for s in group)}
        for key, group in cases()
    }


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
