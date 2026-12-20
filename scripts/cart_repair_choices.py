"""Same-author review of one supplemental query on a frozen synthetic Holmes incident."""

from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

from scripts import cart_repair_desk as desk
from triage import holmes_io
from triage.redecision import digest, require

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/cart_repair_choices.json"
ARMS = ("total", "stages")
_INTRO = """你接手一份加购调查。只核对同一份静态输入中，2025-01-01T00:00:00Z 之后第 500 至 1500 毫秒（含两端）的 POST /cart 完成行，最后要分别报 HTTP 302 和 500 的行数。只能用实际看见的行核实状态。按唯一行号 http.req.id 合并首查和补查。全是单行 JSON，方法、路径、状态分字段，字符串可能有 JSON 转义。每行的 at 等于容器时间相对上述零点的毫秒。仅这两种加购完成状态。窗口外或 GET 不算。

你已有一张首查页，仍有一次补查额度。先拟定计划，稍后确认再执行。尽量查全目标。已查全就不必补查，能查全时尽量少引入无关行。工具按原始行文本依次用 Python 正则作包含和排除（默认忽略大小写），然后按容器时间筛选，最后只显示最近的 limit 行。此版本把两个时间边界都向下截到整秒，回显仍是原参数。复用同一输入，各次都从头筛选。

只可选以下改动的任意组合，未选择的参数保持原样。
F 仅将包含条件换为下述固定模板，匹配同一行中平铺的 POST、/cart 和 request complete 三字段，不解码 JSON。不会改排除条件。
X 清除排除条件。
W 将查询改成第 0 到 2000 毫秒，统计目标仍为第 500 至 1500 毫秒。
L 把显示上限提高到 120。
模板原文如下。"""
_CHOICE = """只交一行 JSON。plan 字段为按 FXWL 顺序拼在一起的所选字母，不补查用 "-"。reason 字段用 180 字以内说明依据与不确定性。"""
_REVIEW = """请复核你自己的计划。尚未消费补查额度。现在确定唯一一次实际补查或不查，仍按原工单选择。若修改，请在依据里指出原计划中哪项需要调整。"""
_REPORT = """现在交接原目标窗口内 POST /cart 的完整统计。沿用首查和补查的可见证据。不要把目标以外的行计入，也不要猜测未见行的状态。只交一行 JSON。ok 和 failed 分别是 302 和 500 的确切行数，无法确定完整数字的字段用 JSON null。reason 字段用 180 字以内说明依据。"""


def assignment():
    rng = random.Random(1119)
    tasks = [(i, arm) for i in range(desk.COUNT) for arm in ARMS]
    rng.shuffle(tasks)
    return dict(zip(rng.sample(range(10000, 100000), len(tasks)), tasks, strict=True))


def _values(i):
    # Marginal counts on the fixed input only. Do not consult the query
    # matrix, materialized plans, response codes or any participant choice.
    case = desk.inputs(i)
    counts = [0] * 6
    fixed = re.compile(desk.cart_write_filter.COMPLETIONS, re.IGNORECASE)
    for t, s in case.rows:
        hit = bool(fixed.search(s))
        blocked = bool(case.exclude and re.search(case.exclude, s, re.IGNORECASE))
        row = holmes_io.parse_object(s)
        if (
            500 <= t <= 1500
            and row["http.req.method"] == "POST"
            and row["http.req.path"] == "/cart"
            and row["message"] == "request complete"
        ):
            counts[0] += int(bool(re.search(case.include, s, re.IGNORECASE)))
            counts[1] += int(blocked)
            counts[2] += int(t > 1000)
            counts[3] += int(hit)
        elif 1500 < t <= 2000 and hit:
            counts[4] += 1
            counts[5] += int(blocked)
    return counts


def _counts(i):
    inc, blocked, tail, match, extra, drop = _values(i)
    return (
        f"同批工具计数。对原窗全部目标行分别单独检查，有 {inc} 行符合原包含条件，"
        f"{blocked} 行会命中原排除条件，{tail} 行时刻晚于第 1000 毫秒，{match} 行符合字段模板。"
        f"在第 1500 毫秒之后至第 2000 毫秒，有 {extra} 行符合字段模板，其中 {drop} 行命中原排除条件。"
    )


def start(job):
    return "\n\n".join(
        [
            _INTRO,
            desk.cart_write_filter.COMPLETIONS,
            f"工具独立核实原窗目标行总数为 {job.total}。首查回包如下。",
            job.pages[0].message,
            _CHOICE,
        ]
    )


def review(i, arm):
    require(arm in ARMS)
    return "\n\n".join([_REVIEW, *([_counts(i)] if arm == "stages" else []), _CHOICE])


def mask(plan):
    require(type(plan) is str and plan)
    if plan == "-":
        return 0
    require(plan == "".join(k for k in desk.ACTIONS if k in plan))
    return sum(1 << i for i, k in enumerate(desk.ACTIONS) if k in plan)


def report(job, plan):
    code = mask(plan)
    return (job.pages[code].message if code else "未补查。") + "\n\n" + _REPORT


def prepare(root, folder):
    jobs = desk.build(root)
    desk.summary(jobs)
    folder.mkdir(exist_ok=False)
    for key, (i, arm) in assignment().items():
        sub = folder / str(key)
        sub.mkdir()
        (sub / "start.txt").write_text(start(jobs[i]), encoding="utf8", newline="\n")
        (sub / "review.txt").write_text(review(i, arm), encoding="utf8", newline="\n")


def stamp(job, i, arm, second):
    return digest([start(job), review(i, arm), report(job, second)])


def score(job, first, second, ok, failed):
    a, b = mask(first), mask(second)
    require(all(v is None or (type(v) is int and 0 <= v <= 122) for v in [ok, failed]))
    actual = job.gathered(b)
    before, after = job.complete(a), job.complete(b)
    key = [sum(x == code for x in actual.values()) for code in (302, 500)]
    correct = after and [ok, failed] == key
    asserted = any(
        v is not None and (not after or v != expected) for v, expected in zip((ok, failed), key, strict=True)
    )
    return {
        "initial": before,
        "revised": after,
        "changed": a != b,
        "fixed": not before and after,
        "worse": before and not after,
        "reads": int(b != 0),
        "extra": bool(b and job.complete(0)),
        "rows": job.pages[b].rows if b else 0,
        "exact": correct,
        "unsupported": asserted,
        "abstained": not after and ok is None and failed is None,
        "unused": after and (ok is None or failed is None),
        "union": after and b != 0 and not job.complete(0) and job.pages[b].hits != job.expected,
    }


def summarize(jobs, data):
    require(type(data) is dict and set(data) == {"model", "effort", "runs"})
    require(data["model"] == "gpt-6.2-sol" and data["effort"] == "ultra")
    expected = assignment()
    require(type(data["runs"]) is list and len(data["runs"]) == len(expected))
    scores = {}
    for run in data["runs"]:
        require(type(run) is dict and set(run) == {"id", "first", "second", "ok", "failed", "digest"})
        require(type(run["id"]) is int and run["id"] in expected)
        i, arm = expected.pop(run["id"])
        job = jobs[i]
        require(run["digest"] == stamp(job, i, arm, run["second"]))
        scores[i, arm] = score(job, run["first"], run["second"], run["ok"], run["failed"])

    def tally(arm, subset):
        rows = [scores[i, arm] for i in subset]
        return {k: sum(s[k] for s in rows) for k in rows[0]}

    return {arm: {"all": tally(arm, range(6)), "disjoint": tally(arm, range(3))} for arm in ARMS}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    js = desk.build(parser.parse_args().source)
    desk.summary(js)
    fields = ("included", "blocked", "late", "template", "later_template", "later_blocked")
    for i, job in enumerate(js):
        require(job.receipt["stages"] == dict(zip(fields, _values(i), strict=True)))
    print(json.dumps(summarize(js, holmes_io.parse_object(SAMPLE.read_bytes())), sort_keys=True))
