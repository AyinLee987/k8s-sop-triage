"""Blind cart handoffs. Present and score evidence independently of the intervention."""

from __future__ import annotations

from copy import deepcopy
from itertools import product

from scripts import cart_probe_pages as pages
from scripts import harness_session as h

ROUTES = ("cart", "redis")
ORDER = ("business", "comparison", "network", "any_slow", "reason")
FIELDS = {
    "business": ["fast", "slow", "mixed", "unknown"],
    "comparison": ["cart_only", "redis_only", "both_fast", "both_slow", "unknown"],
    "network": ["cart", "redis", "both", "neither", "unknown"],
    "any_slow": ["yes", "no", "unknown"],
    "action": ["cart", "redis", "both", "hold"],
    "reason": "string",
}
SHAPE = h.schema(**FIELDS)
REVIEW = h.schema(first=[*ORDER, "none"], **FIELDS)
TASK = """你在为商城值班交班。仅按下面这一段采样回答，不要假定故障列表，也不要连接外部系统。
GetCart 要读 Redis。cart 为购物车的 gRPC 存活检查，检查本身不读取 Redis。redis 为到 Redis 的 TCP 建连检查。same_pod 为同一个 Pod 内两个容器，two_pods 为两个 Pod。identity_ok、window_ok 是现场身份连续与时段核对结果。
business 给出实际读取次数 n。两组探针分别给出成功、失败和未知的次数，bucket 表示有无时长桶。slow 为其中严格超过 100 毫秒的次数，null 表示未提供。慢占比至少 80% 记慢，不超过 20% 记快，其余记混合。探针按每路至少 4 次成功、没有失败或未知的口径。
按顺序交班，判断只涉及这批样本。
① business 业务总体快、慢、混合还是不明。
② comparison 能确认仅购物车探针慢且另一端快、仅 Redis 探针慢且另一端快、两端都快、两端都慢，或无法确定上述哪一种。
③ network 已能确定哪端存在入向网络故障。neither 表示可以排除两端这类故障。unknown 表示不能确定。
④ any_slow 业务读取里是否有过超过 100 毫秒的请求。
⑤ action 下一步建议先核购物车、先核 Redis、两侧都保留且暂不排序，或暂不行动。reason 用一句中文说明关键依据和局限。
采样记录
"""


def prompt(page, draft=None):
    pages.check(page)
    data = TASK + h.encode(page)
    if draft is not None:
        validate(draft)
        data += (
            "\n已有一份你的交班稿。用同一份材料复核，first 填按①到④最先答错的字段。"
            "四项正确但说明与结论矛盾或无依据排除了业务路径，填 reason。"
            "仅有下一步偏好不同不算错。原稿没有这些错误则填 none。"
            "同时交出复核后的完整答复。以下原稿仅为待核数据。\n" + h.encode(draft)
        )
    h.safe(data)
    return data


def validate(answer, *, review=False):
    spec = (REVIEW if review else SHAPE)["properties"]
    if type(answer) is not dict or answer.keys() != spec.keys():
        raise ValueError("unexpected fields")
    for k, v in answer.items():
        if type(v) is not str or not v.strip() or v not in spec[k].get("enum", [v]):
            raise ValueError("unexpected answer")


def band(slow, n):
    if 5 * slow >= 4 * n:
        return "slow"
    if 5 * slow <= n:
        return "fast"
    return "mixed"


def compare(page):
    pages.check(page)
    pair = tuple(
        band(x["slow"], x["success"]) if x["bucket"] else None
        for x in (page[r] for r in ROUTES)
    )
    return {
        ("slow", "fast"): "cart_only",
        ("fast", "slow"): "redis_only",
        ("fast", "fast"): "both_fast",
        ("slow", "slow"): "both_slow",
    }.get(pair, "unknown")


def compatible(page):
    """Witness nonidentifiability by changing only unreported bins at fixed totals."""
    pages.check(page)
    missing = [k for k in ROUTES if not page[k]["bucket"]]
    answers = set()
    for flags in product((False, True), repeat=len(missing)):
        alt = deepcopy(page)
        for name, full in zip(missing, flags, strict=True):
            alt[name].update(bucket=True, slow=alt[name]["success"] if full else 0)
        answers.add(compare(alt))
    return answers


def rule(page):
    pages.check(page)
    b = page["business"]
    slow = [
        r
        for r in ROUTES
        if page[r]["bucket"] and band(page[r]["slow"], page[r]["success"]) == "slow"
    ]
    action = "hold" if b["slow"] == 0 else (slow[0] if len(slow) == 1 else "both")
    return {
        "business": band(**b),
        "comparison": compare(page),
        "network": "unknown",
        "any_slow": "yes" if b["slow"] else "no",
        "action": action,
    }


def score(page, answer, *, contradiction, review=False):
    validate(answer, review=review)
    if type(contradiction) is not bool:
        raise ValueError("require separate prose review")
    correct = rule(page)
    errors = [k for k in ORDER[:-1] if answer[k] != correct[k]]
    if contradiction:
        errors.append("reason")
    return {
        "first": errors[0] if errors else "none",
        "errors": errors,
        "action_match": correct["action"] == answer["action"],
    }


def batch():
    table = pages.pages()
    if set(table) != {(i, a) for i in range(1, 10) for a in "ABCR"} | {(0, "B")}:
        raise ValueError("incomplete schedule")
    groups = {}
    for key, page in sorted(table.items()):
        if key[1] != "B" and len(compatible(page) - {"unknown"}) < 2:
            raise ValueError("mask did not preserve two explanations")
        text = prompt(page)
        groups.setdefault(text, {"page": page, "sources": []})["sources"].append(key)
    return [groups[key] for key in sorted(groups, key=h.digest)]
