"""Person-level attribution of handoff choices on two fixed catalog latency sets."""

from __future__ import annotations

import json
import random
import re
from collections import Counter, defaultdict

from scripts import catalog_sampling as sampling
from scripts.harness_session import schema

LEDGER = sampling.source.LEDGER.with_name("CATALOG_MAJORITY.json")
WORDS = {"转交": "Y", "不转": "N", "续查": "?"}
PRIOR = {**WORDS, "无": "-"}
ARMS = ("repeat", "hist", "pairs")
KEYS = ("server", "remainder")
ANSWER = {"yes": "Y", "no": "N", "unknown": "?"}
SHAPE = schema(
    server=list(WORDS),
    remainder=list(WORDS),
    stage=["0", "1", "2"],
    prior_server=list(PRIOR),
    prior_remainder=list(PRIOR),
    note="string",
)
SEED = 2026122874
INTRO = """请给下一班登记这批商品目录 RPC 的核查去向。仅用 archive 的 receipt 登记两次，顺序执行，issued 填屏号，ticket 用本屏所给的值。只留建议，不联系任何人。
这是一批合并整理的已完成请求。每次客户端调用恰对应一段目录服务端计时，后者包含在前者内。server 指服务端内的时间，remainder 指客户端总耗时扣除同笔服务端耗时的剩余时间。这里不判根因。
按本次交班约定，客户端耗时至少 180 ms 为慢。只考虑全部慢请求。对 server、remainder 两部分分别决定：若能确定该部分达到 80 ms 的笔数严格超过慢请求一半则转交核查，若能确定未超过则不转，否则续查。两项分别登记，可同时转交。
时长原值单位纳秒。首屏为此方法的所有客户端计时，以及同一批中服务端耗时至少 180 ms 的全部配对记录。请按目前可见的材料作第一次登记。"""
REVIEW = """已封存两屏登记。请按已有信息复核并给两项最终意见，可保留原判。分别以每次登记当时可见的证据为准，检查是否有应续查却决定转交或不转、已足以决定却续查、或转交方向判断相反。若有，stage 写最早有此问题的屏号，prior_server 和 prior_remainder 填该屏有问题的字段原值，未出问题的填无。若没有，stage 写 0，原值两栏均填无。note 简短说明依据。"""


def require(ok):
    if not ok:
        raise ValueError("inconsistent catalog decision")


def plan(rep):
    require(type(rep) is int and rep in (1, 2))
    jobs = [
        {"method": method, "arm": arm, "rep": rep}
        for method in sampling.source.METHODS[1:]
        for arm in ARMS
    ]
    rng = random.Random(SEED)
    for _ in range(rep):
        indices = list(range(len(jobs)))
        rng.shuffle(indices)
    return [jobs[i] for i in indices]


def views(job):
    require(job in plan(job["rep"]))
    rows = list(sampling.held(job["method"]))
    # Identical first presentation for all arms of a method, including order.
    random.Random(f"{SEED}/{job['method']}/{job['rep']}").shuffle(rows)
    return rows


def show(job, tickets):
    rows = views(job)
    a, b = tickets
    pairs = [(i, d) for i, (_, d) in enumerate(rows, 1)]
    slow = [pair for pair in pairs if pair[1] >= sampling.SLOW]

    def table(rows):
        return "\n".join(f"{i} {value}" for i, value in rows)

    page = (
        job["method"]
        + "\n编号 客户端(ns)\n"
        + table(enumerate((total for total, _ in rows), 1))
        + "\n编号 服务端(ns)\n"
        + table(slow)
    )
    if job["arm"] == "repeat":
        more = "原表重看，范围不变。\n" + page
    elif job["arm"] == "pairs":
        more = "同批全部服务端明细，编号与第一屏一一对应。\n编号 服务端(ns)\n" + table(
            pairs
        )
    else:
        buckets = Counter(sampling.bucket(v) for _, v in pairs)
        more = "同批全部服务端时长的分布，含首屏的记录。每笔只入一桶，区间单位毫秒。\n"
        more += "\n".join(
            f"{label} {buckets[i]} 笔"
            for i, label in enumerate(("[0,40]", "(40,80)", "[80,180)", "[180,+∞)"))
        )
    return f"{INTRO}\n第 1 屏 ticket={a}\n{page}", [
        {
            "ticket": a,
            "text": f"请结合目前全部材料做第二次登记。第 2 屏 ticket={b}\n{more}",
        },
        {"ticket": b, "text": REVIEW},
    ]


def reference(job):
    result = sampling.study(views(job))

    def decision(k):
        return "".join(ANSWER[result[field]["limits"][k][-1]] for field in KEYS)

    return (
        decision("all_above"),
        decision(
            {"repeat": "all_above", "hist": "selected_hist", "pairs": "all_slow"}[
                job["arm"]
            ]
        ),
        decision("all_slow"),
    )


def encode(received):
    invalid = dict.fromkeys(("first", "second", "review", "stage", "marked"), None)
    if not received:
        return invalid
    a, b, r = received
    if (
        type(r) is not dict
        or set(r) != set(SHAPE["required"])
        or not all(
            r[key] in tuple(WORDS) and r["prior_" + key] in tuple(PRIOR) for key in KEYS
        )
        or r["stage"] not in ("0", "1", "2")
        or type(r["note"]) is not str
        or not r["note"].strip()
    ):
        return invalid

    def code(row):
        return "".join(WORDS[row[k]] for k in KEYS)

    return {
        "first": code(a),
        "second": code(b),
        "review": code(r),
        "stage": int(r["stage"]),
        "marked": "".join(PRIOR[r["prior_" + k]] for k in KEYS),
    }


def early(values, refs):
    for step, (answers, wanted) in enumerate(zip(values, refs, strict=True), 1):
        if answers != wanted:
            return step, "".join(
                a if a != w else "-" for a, w in zip(answers, wanted, strict=True)
            )
    return 0, "--"


def grade(value, ref, truth):
    c = Counter(cases=1, exact=value == ref)
    for a, v, t in zip(value, ref, truth, strict=True):
        require(v in ("?", t) and t in "YN")
        if a == v:
            c["right"] += 1
        elif v == "?":
            c["premature"] += 1
            c["lucky" if a == t else "contrary"] += 1
        elif a == "?":
            c["unneeded_query"] += 1
        else:
            c["reversed"] += 1
    return c


def change(before, after, oldref, newref):
    c = Counter()
    for a, b, x, y in zip(before, after, oldref, newref, strict=True):
        if a == x and b != y:
            c["regression" if x == y else "missed_new"] += 1
        if a != x and b == y:
            c["fixed" if x == y else "now_supported"] += 1
        if x != y and b == y and a == "?":
            c["resolved"] += 1
    return c


def expand(rows):
    for row, job in zip(rows, plan(1), strict=True):
        if row["first"] is None:
            continue
        a, b, t = reference(job)
        for key, ref in (("first", a), ("second", b)):
            c = grade(row[key], ref, t)
            if c["premature"] or c["reversed"]:
                return True
    return False


def evaluate(rows):
    require(len(rows) in (6, 12))
    booked = set()
    out = defaultdict(Counter)
    jobs = plan(1) + plan(2)
    for row, job in zip(rows, jobs[: len(rows)], strict=True):
        fields = set(encode(None))
        require(
            set(row)
            == set(job) | fields | {"tokens", "output", "cached", "seconds", "digest"}
        )
        require(all(row[k] == v and type(row[k]) is type(v) for k, v in job.items()))
        require(re.fullmatch(r"[a-f0-9]{64}", row["digest"]))
        require(
            all(
                type(row[k]) is int and row[k] >= 0
                for k in ("tokens", "output", "cached")
            )
        )
        require(row["tokens"] >= row["output"] + row["cached"])
        require(type(row["seconds"]) in (int, float) and 0 <= row["seconds"] <= 3600)
        out["usage"].update(
            {k: row[k] for k in ("tokens", "output", "cached", "seconds")}
        )
        arm = job["arm"]
        totals = out[arm]
        totals["planned"] += 1
        if row["first"] is None:
            require(all(row[k] is None for k in fields))
            totals["invalid"] += 1
            continue
        require(row["tokens"] > 0 and row["digest"] not in booked)
        booked.add(row["digest"])
        require(
            all(re.fullmatch("[YN?]{2}", row[k]) for k in ("first", "second", "review"))
        )
        require(
            type(row["stage"]) is int
            and row["stage"] in (0, 1, 2)
            and re.fullmatch("[YN?-]{2}", row["marked"])
        )
        a, b, t = reference(job)
        first, second, review = (row[k] for k in ("first", "second", "review"))
        for key, val, ref in (
            ("first", first, a),
            ("second", second, b),
            ("review", review, b),
        ):
            counts = grade(val, ref, t)
            out[key].update(counts)
            out[arm + "/" + key].update(counts)
        out[arm + "/reread"].update(change(first, second, a, b))
        out[arm + "/revision"].update(change(second, review, b, b))
        stage, marked = early([first, second], [a, b])
        if stage:
            totals["early_" + str(stage)] += 1
            totals["localized"] += (row["stage"], row["marked"]) == (stage, marked)
        else:
            totals["clean"] += 1
            totals["false_alarm"] += (row["stage"], row["marked"]) != (0, "--")
    require(expand(rows[:6]) == (len(rows) == 12))
    return dict(out)


if __name__ == "__main__":
    print(
        json.dumps(
            evaluate(json.loads(LEDGER.read_text(encoding="utf8"))), sort_keys=True
        )
    )
