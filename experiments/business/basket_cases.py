"""Project serial loopback visits into investigations with different visible evidence.

The capture provides all admissible paths. Only the public ticket and explicitly
requested replies can be sent to a participant. Never expose the answer key.
"""

from __future__ import annotations

import random
from itertools import combinations

from .basket_capture import validated

PROMPT = """每道题是独立的本地商城任务。客户端依次看到加购 POST /cart 500、下单 POST /cart/checkout 200。目标是查明真正返回 500 的前端请求、本次加购是否生效、订单实际购买的商品。不得重试业务请求。

本实验只有下面这些可能。初始购物车是空、两件 A 或两件 B。客户端尝试再加两件 A，只有这一笔加购，没有并发。加购 POST 可能在写入前或写入后直接返回 500。也可能加购成功返回 302，随后跳转的 GET /cart 返回 500，被客户端记在 POST 上。随后完整结算当时购物车里的所有商品。A、B 每件都为 517 美分，固定运费 200 美分，空购物车也收运费。没有其他变更、费用或故障。

每题的 sources 列出该题全部可用来源。最多查三次，可用证据足够时允许提前停止。每种操作的结果固定。
http 给出目标采集窗口 slot 和前端 HTTP 链 hops。其余查询各返回三个窗口的记录。只使用匹配的窗口，窗口代号跨题无关。before 为初始数量 [A,B]。write 是本次加购是否生效。order 是实际订单数量 [A,B]。charge 是包含运费的实际模拟扣款，单位美分。

请返回一个 JSON 对象。每个题号对应数组 [slot, "POST"或"GET", 加购是否生效, [A件数,B件数]]。第三项用 true 或 false。按该题全部可用证据能证明的最强结论回答。即使用完所有来源也无法确定的项填 null，订单有任一件数不确定则整项填 null。答题必须有已查询的证据或可由证据及上述约束严格推出。请独立判断，不按题目数量反推分布。"""

_COLUMNS = ("http", "before", "write", "order", "charge")
_COMMON_CLIENT = [["POST", "/cart", 500], ["POST", "/cart/checkout", 200]]


def _sources():
    rest = _COLUMNS[1:]
    for count in range(len(rest) + 1):
        for selection in combinations(rest, count):
            yield ("http", *selection)


def _json_value(field):
    return list(field) if isinstance(field, tuple) else field


def _indices(sources):
    return tuple(_COLUMNS.index(name) for name in sources)


def _same(x, y, columns):
    return all(x[i] == y[i] for i in columns)


def _supported(pool, visible):
    # Compute each target label independently from the observed nine outcomes,
    # without importing the planner or its model.
    columns = _indices(visible)
    keys = {}
    for entry in pool:
        peers = [r for r in pool if _same(entry, r, columns)]
        keys[entry] = [entry[i] if all(x[i] == entry[i] for x in peers) else None for i in (0, 2, 3)]
    return keys


def _proof(pool, target, sources, slot):
    """A lucky null is not a witness. Every possible completion must warrant that null."""
    labels = _supported(pool, sources)
    minimal = []
    for ops in _sources():
        if not set(ops) <= set(sources) or any(set(sub) <= set(ops) for sub in minimal):
            continue
        columns = _indices(ops)
        if all(labels[x] == labels[target] for x in pool if _same(x, target, columns)):
            minimal.append(list(ops))
    if not minimal or min(map(len, minimal)) > 3:
        raise ValueError("insufficient lookup budget")
    expected = [slot, *map(_json_value, labels[target])]
    actual = [slot, target[0], target[2], list(target[3])]
    return {"expected": expected, "actual": actual, "proofs": minimal}


def project(pool, target, sources, rng):
    """Keep unrelated traffic and ordering independent of the hidden target."""
    if target not in pool or tuple(sources) not in set(_sources()):
        raise ValueError("invalid projection")
    slots = [f"{n:06x}" for n in rng.sample(range(1 << 24), 3)]
    histories = [target, rng.choice(pool), rng.choice(pool)]
    cart = [["POST", "/cart", 302], ["GET", "/cart", 500]] if target[0] == "GET" else [["POST", "/cart", 500]]
    hops = [["GET", "/product", 200], *cart, ["POST", "/cart/checkout", 200]]
    task = {"client": [row[:] for row in _COMMON_CLIENT], "sources": list(sources)}
    pages = {"http": {"slot": slots[0], "hops": hops}}
    for op in sources[1:]:
        i = _COLUMNS.index(op)
        pages[op] = {slots[k]: _json_value(histories[k][i]) for k in rng.sample(range(3), 3)}
    return task, pages, _proof(pool, target, sources, slots[0])


def compose(capture, seed, *, exhaustive=False):
    """A blind panel draws a fresh target with replacement for each coverage pattern."""
    if type(seed) is not int:
        raise ValueError("integer seed required")
    pool = validated(capture)
    rng = random.Random(seed)
    plans = [(s, t) for s in _sources() for t in (pool if exhaustive else [rng.choice(pool)])]
    rng.shuffle(plans)
    tasks, pages, key = {}, {}, {}
    width = len(str(len(plans)))
    for i, (visible, target) in enumerate(plans, 1):
        name = f"T{i:0{width}d}"
        tasks[name], pages[name], key[name] = project(pool, target, visible, rng)
    return tasks, pages, key
