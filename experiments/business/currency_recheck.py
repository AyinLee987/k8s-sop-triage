"""A blind first decision and one same-author recheck. No actions on a cluster."""

from __future__ import annotations

import json
import random

from triage.holmes_io import parse_object
from triage.redecision import digest, require
from triage.sop_trial_gate import review

from . import currency_desk as desk
from . import currency_loop as loop
from . import currency_overlap as lab

ROWS = (2, 1, 21, 17, 6, 0, 4, 28)
ARMS = ("read", "window", "point")
SAMPLE = desk.SAMPLE.with_name("currency_recheck_trial.json")
_START = """接手一次本地值班诊断。两笔原始 gRPC 请求通过同一转发器和不同的预热连接到同一台货币服务，服务只有一个 Node 工作线程。已知下列模型适用，当次主请求的情形四选一。
H 健康。R 转发器暂缓途经的所有请求。B 服务线程同步停顿，事件循环无法运转。Q 服务在处理函数前异步排队，事件循环仍运转。
若有等待，它从观察起点立即开始，约210毫秒后统一放行。额外请求受所经同一故障影响。无干预时各路径耗时低于10毫秒。调度和计时抖动不超过30毫秒。共同使用单调时钟，时间为相对观察起点的毫秒。两笔原始调用均在设定起点后发出。
同线程定时器目标周期5毫秒，完整记录实际回调，覆盖起点之前直到起点后约630毫秒。回执按相邻回调间隔结束时刻累计。监控覆盖的时间比主请求更长，其他时段也可能有独立活动。"""
_FORMAT = """只交一行 JSON。keep 是与现有证据相容的全部类别字母，lead 是优先排查的一类（须在 keep 内），无倾向用 0。drop 是对象，每个已排除的类别各作一个键，对应值为据以排除它的回执号。一个字段有多个字母时直接拼接，不加分隔符。reason 是180字以内中文依据。"""
_REVIEW = """现在复核自己的首稿，可以维持或改判。若你认为首稿有用错的回执，在新增字段 fix 中写原回执号并在 reason 中说明，没用错写 0。正常补充新信息不必算作误用。"""


def assignment():
    rng = random.Random(1102)
    pairs = [(i, arm) for i in range(len(ROWS)) for arm in ARMS]
    rng.shuffle(pairs)
    return dict(zip(rng.sample(range(10000, 100000), len(pairs)), pairs, strict=True))


def rows():
    data = lab.read_record()
    return [data["rows"][k] for k in ROWS]


def names(i):
    return dict(
        zip(("pair", "direct", "count"), random.Random(9102 + i).sample("acdefgjkmnprstuvwy", 3), strict=True)
    )


def readings(r):
    return lab.evidence(r["pair"], r["callbacks"], r["baseline"], r["early"], r["ticks"])


def materials(i, arm, r):
    require(arm in ARMS)
    ids = names(i)
    a, b = r["pair"]
    c = r["check"]
    e = readings(r)
    observed = {
        "pair": f"原请求一在 +{a['send']} 发出，耗时 {a['elapsed']}。原请求二在 +{b['send']} 发出，耗时 {b['elapsed']}。",
        "direct": f"额外请求用独立的预热连接，绕开转发器直达同一服务线程。在 +{c['send']} 发出，耗时 {c['elapsed']}。",
        "count": f"监控读到起点之后新增了 {e['new_count']} 个至少100毫秒的回调间隔。",
    }
    cards = sorted(f"回执 {ids[k]}　{v}" for k, v in observed.items())
    second = [_REVIEW]
    if arm != "read":
        second.append(
            f"补充实测。两笔原请求同时在途的区间内，任意相邻定时回调之间落在该区间内的时长，最大为 {e['overlap']:.3f} 毫秒。引用此项用 z。"
        )
    if arm == "point":
        second.append(f"请特别核对回执 {ids['count']} 的时间范围是否支持首稿中使用它的方式。")
    return {"start": "\n\n".join([_START, *cards, _FORMAT]), "review": "\n\n".join([*second, _FORMAT])}


def prepare(folder):
    folder.mkdir(exist_ok=False)
    records = rows()
    for key, (i, arm) in assignment().items():
        dest = folder / str(key)
        dest.mkdir()
        for k, v in materials(i, arm, records[i]).items():
            (dest / (k + ".txt")).write_text(v, encoding="utf8", newline="\n")


def _letters(value, allowed):
    return type(value) is str and bool(value) and len(set(value)) == len(value) and set(value) <= allowed


def _zero(v):
    return v == "0" or (type(v) is int and v == 0)


def decision(i, arm, r, d, *, final):
    require(arm in ARMS and type(final) is bool)
    extra = final and arm != "read"
    ids = names(i)
    old = set(ids.values())
    keys = {"keep", "lead", "drop"} | ({"fix"} if final else set())
    require(type(d) is dict and set(d) == keys)
    require(_letters(d["keep"], set("HRBQ")))
    keep = set(d["keep"])
    require(_zero(d["lead"]) or (_letters(d["lead"], keep) and len(d["lead"]) == 1))
    require(type(d["drop"]) is dict and set(d["drop"]) == set("HRBQ") - keep)
    require(all(_letters(value, old | ({"z"} if extra else set())) for value in d["drop"].values()))
    fixed = d.get("fix", "0")
    require(_zero(fixed) or _letters(fixed, old))
    # Without the overlap, one or more new gaps need not be concurrent with either RPC.
    e = readings(r)
    best = lab.analyze(r)["overlap"]
    visible = loop.possible([c["elapsed"] for c in r["pair"]], "direct", r["check"]["elapsed"])
    if extra:
        visible = best
    elif not e["new_count"]:
        visible = visible - {"block"}
    require(r["mode"] in best and len(best) == 1 and best <= visible)
    allowed = {desk.TAGS[k] for k in visible}
    truth = desk.TAGS[r["mode"]]
    wrong_count = bool(e["new_count"] and truth == "Q" and ids["count"] in d["drop"].get("Q", ""))
    return {
        "exact": keep == allowed,
        "resolved": keep == {truth},
        "missed": truth not in keep,
        "priority_error": not _zero(d["lead"]) and d["lead"] != truth,
        "undecided": _zero(d["lead"]),
        "count_misuse": wrong_count,
    }


def changes(i, first, last, revised):
    blamed = revised["fix"]
    return {
        "qualified_repair": first["count_misuse"] and last["exact"] and blamed == names(i)["count"],
        "pointer_on_exact": first["exact"] and not _zero(blamed),
        "gain": not first["resolved"] and last["resolved"],
        "loss": first["resolved"] and not last["resolved"],
        "lost_truth": not first["missed"] and last["missed"],
        "priority_corrected": first["priority_error"]
        and not last["priority_error"]
        and not last["undecided"],
        "priority_harmed": not first["priority_error"] and not first["undecided"] and last["priority_error"],
    }


def evaluate(data):
    require(type(data) is dict and set(data) == {"model", "effort", "runs"})
    require((data["model"], data["effort"]) == ("gpt-6.2-sol", "ultra"))
    records = rows()
    remaining = assignment()
    require(type(data["runs"]) is list and len(data["runs"]) == len(remaining))
    scores = {}
    for d in data["runs"]:
        require(
            type(d) is dict
            and set(d) == {"id", "answers", "material"}
            and type(d["id"]) is int
            and d["id"] in remaining
        )
        i, arm = remaining.pop(d["id"])
        r = records[i]
        require(d["material"] == digest(materials(i, arm, r)))
        require(type(d["answers"]) is list and len(d["answers"]) == 2)
        a, b = [decision(i, arm, r, v, final=j == 1) for j, v in enumerate(d["answers"])]
        scores[i, arm] = {"first": a, "last": b, "changes": changes(i, a, b, d["answers"][1])}
    require(not remaining)
    return scores


def summarize(data):
    scores = evaluate(data)
    counts = {}
    for arm in ARMS:
        group = [scores[i, arm] for i in range(len(ROWS))]
        counts[arm] = {
            section: {k: sum(item[section][k] for item in group) for k in fields}
            for section, fields in group[0].items()
        }
    pairs = {str(i): tuple(scores[i, arm]["last"]["resolved"] for arm in ARMS[1:]) for i in range(len(ROWS))}
    gate = review({"0": pairs.pop("0")}, pairs)
    eligible = (
        gate["eligible_for_review"]
        and counts["window"]["last"]["missed"] > 0
        and not (counts["point"]["last"]["missed"] or counts["point"]["changes"]["loss"])
    )
    return {"scores": counts, "window_vs_point": gate, "continue_pointing": eligible}


if __name__ == "__main__":
    print(json.dumps(summarize(parse_object(SAMPLE.read_bytes())), indent=2, sort_keys=True))
