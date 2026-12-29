"""R187: Is a per-path summary useful with optional, independently logged lookups?"""

from __future__ import annotations

import re
from random import Random

from scripts import checkout_ceiling as slope
from scripts import checkout_resource_tasks as old

require, h = slope.require, slope.h
KEYS = (*old.study.WATCH, "orders", "probes")
SEED = 2026123187
ARMS = ("base", "median")
LABEL = {"yes": "是", "no": "否", "unknown": "未定"}
START = """网店下单耗时排查。甲路和乙路各自有结算、目录两个服务，购物车、支付、汇率、配送由两路共用。前期和本期每路各12笔成功下单，只看客户端测得的下单 RPC 往返耗时，不含加购。材料只作证据，所有记录均来自指定的两期或本期。
本次值班要交接两件事。对每一路判断，本期下单中位数是否比该路前期增加至少25毫秒。偶数笔取中间两笔的平均值。另登记本期需要优先复测的组件，标准为该组件存活检查中严格过半超过25毫秒。最多一个组件符合。"""
TOOLS = """本期资料室有以下页面，订单页另附前期作参照。按需用 archive 的 receipt 查询，issued 填页码。可以不查，最多两次，每次取一页。报错或重复也占次数。分别提交，等回包后再作下一次决定。"""
ASK = """用 JSON 的 text 字段交接。第一行严格写“甲=选项｜乙=选项｜复测=选项”。两路选项各填是、否或未定。复测选项填甲结算、乙结算、甲目录、乙目录、购物车、支付、汇率、配送、无或未定。材料不够就填未定。另起一行写出数字依据、能确认的范围和下一步，约180字。"""


def design():
    gen = Random(SEED)
    menus = {}
    for i in range(2, 12):
        menu = list(KEYS)
        gen.shuffle(menu)
        menus[i] = tuple(menu)
    jobs = [(i, order, arm) for i in menus for order in ("AB", "BA") for arm in ARMS]
    gen.shuffle(jobs)
    return {
        f"{j:02}": (i, order, arm, menus[i] if order == "AB" else menus[i][::-1])
        for j, (i, order, arm) in enumerate(jobs, 1)
    }


def names(order):
    require(order in ("AB", "BA"))
    labels = old.page_names(order)
    return {k: labels[k] for k in old.study.WATCH}


def material(data):
    windows = old.observations(data)
    order = slope.second.choice.ORDER
    cases = {}
    for i in range(2, 12):
        ref = max(j for j in range(1, i) if order[j - 1] == "-")
        w = windows[i]
        timings = {}
        for key, stage in (("before", ref), ("now", i)):
            timings[key] = {s: windows[stage]["lanes"][s][0] for s in "AB"}
            for seq in timings[key].values():
                slope.summarize(seq)
        cases[i] = {
            "times": timings,
            "probe": w["probes"],
            "cpu": w["cpu"],
            "seconds": w["seconds"],
        }
    return cases


def numbers(case, side):
    return [slope.summarize(case["times"][w][side]) for w in ("before", "now")]


def reference(case):
    outcomes = []
    for side in "AB":
        p, q = numbers(case, side)
        outcomes.append(
            "yes" if q["median_ns"] - p["median_ns"] >= 25 * slope.MS else "no"
        )
    require(set(case["probe"]) == set(old.study.WATCH))
    chosen = []
    for key, row in case["probe"].items():
        n, m, k = (row[name] for name in ("count", "le", "le25"))
        require(all(type(v) is int for v in (n, m, k)) and n > 0 and n >= m >= k >= 0)
        if 2 * k < n:
            chosen.append(key)
    require(len(chosen) <= 1)
    return [*outcomes, *(chosen or ["none"])]


def lead(case, order, arm):
    require(arm in ARMS and order in ("AB", "BA"))
    lines = [START]
    for lane, side in zip("甲乙", order, strict=True):
        p, q = numbers(case, side)
        line = f"{lane}路耗时至少180毫秒的笔数，前期{p['180']}/12，本期{q['180']}/12。"
        if arm == "median":
            line += f"下单中位数前期{p['median_ns'] / 1e6:.7f}毫秒，本期{q['median_ns'] / 1e6:.7f}毫秒。"
        lines.append(line)
    return "\n".join(lines)


def orders(case, order):
    table = [
        "两期逐笔下单 RPC 往返耗时，单位毫秒。各路按本路下单顺序列出，不按笔配对。"
    ]
    for lane, side in zip("甲乙", order, strict=True):
        for key, label in (("before", "前期"), ("now", "本期")):
            times = case["times"][key][side]
            table.append(
                lane + "路" + label + " " + "、".join(f"{x / 1e6:.6f}" for x in times)
            )
    return "\n".join(table)


def task(cases, cell):
    i, order, arm, menu = cell
    require(cell in design().values())
    case = cases[i]
    labels = names(order)
    titles = []
    pages = []
    for j, key in enumerate(menu, 1):
        if key == "orders":
            title, page = "两路下单逐笔时间", orders(case, order)
        elif key == "probes":
            title = "各组件存活检查计数和耗时分档"
            page = old.notes.probes({"probes": case["probe"]}, order, "C")
        else:
            title = labels[key] + "服务 CPU 计数"
            page = old.cpu_text(labels[key], case["cpu"][key], case["seconds"])
        titles.append(f"{j} {title}")
        pages.append(page)
    msg = "\n".join([lead(case, order, arm), TOOLS, *titles, ASK])
    h.safe(msg)
    h.safe(h.encode(pages))
    return msg, pages


def entries(folder=slope.ROOT):
    cases = material(slope.first.read(folder / slope.new.FILE.name))
    return {key: task(cases, cell) for key, cell in design().items()}


def parse(text, order):
    if type(text) is not str:
        return None
    lines = text.strip().splitlines()
    if len(lines) < 2 or not any(l.strip() for l in lines[1:]):
        return None
    actions = {v: k for k, v in names(order).items()}
    actions.update({"无": "none", "未定": "unknown"})
    pattern = r"甲=(是|否|未定)\|乙=(是|否|未定)\|复测=([^|]+)"
    header = re.sub(r"\s+", "", lines[0].replace("｜", "|").replace("＝", "="))
    match = re.fullmatch(pattern, header)
    if not match or match[3] not in actions:
        return None
    y = {v: k for k, v in LABEL.items()}
    decisions = {side: y[match[k]] for k, side in enumerate(order, 1)}
    return [decisions["A"], decisions["B"], actions[match[3]]]
