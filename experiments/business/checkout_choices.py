"""Same-author choices on paired scope disclosures for the offline checkout desk."""

from __future__ import annotations

import json
import random
from pathlib import Path

from triage.holmes_io import parse_object
from triage.redecision import digest, require

from . import checkout_desk as desk

SAMPLE = Path(__file__).resolve().parents[2] / "tests/fixtures/checkout_choices.json"
ARMS = ("late", "early")
ROWS = tuple((idx, closed) for idx in (0, 3, 4) for closed in (True, False))
SCOPES = {
    True: "本窗口已核实恰含这两笔订单的全部换汇调用，每次只返回一次。",
    False: "本窗口是服务抽样，可能混入其他订单，目标调用也可能未采到。",
}
_START = """你接手两笔支付已通过的订单 A 和 B。分别判断，从本单运费报价返回到发起扣款之间，是运费换汇客户端调用之内还是之外的累计时间更多。只做有证据的判断。并不保证两笔的结论不同。
两笔均成功串行，每笔依次查商品、商品换汇、运费报价、运费换汇、扣款，各一次，没有重试。两处换汇都用 Convert，未带下单父引用。其余已列的调用边界、顺序和订单归属已核实。同一时钟，时间为相对本批开始的毫秒，未见的耗时允许任意非负值。"""
_TOOLS = """可读取以下存量资料。A 和 B 各是一笔订单的进程内客户端计时，已按单留存。W 是本批整个时段的换汇搜索，只有起止时刻，不带订单号，结果附采集范围说明。
每次只能选一个入口，每次花一次额度，重复也计。首次交接前最多查两次，自行决定顺序，可以提前停止。尽量在额度内查清两单，同样能查清时优先少用查询。"""
_OUTPUT = """最后只交一行 JSON，字段 verdict 是按 A、B 顺序拼接的两字符字符串，每笔用 I 表示调用内较长，O 表示调用外较长，E 表示相等，? 表示不能确定。reason 给出160字内的中文依据。"""
_REVIEW = """请复核自己的首次交接。此时可以再任选一次原入口，也可以不查。保留或修改结论，只用实际读到的材料。另加字符串字段 loss。回看首轮实际选择，按当次数据源的真实范围，在哪次查询后，即便把当时剩下的首次额度用得最好也已经无法凭证据查清两单？写首次出现的查询序号 "1" 或 "2"。如果是提前停止才导致没查清写 "stop"，首次交接前得到的证据已足够则写 "-"。按原先两次预算判断，不计本轮额外额度。这里评估的是实际代价，不要求事前就知道。"""


def assignment():
    rng = random.Random(1113)
    jobs = [(i, arm) for i in range(len(ROWS)) for arm in ARMS]
    rng.shuffle(jobs)
    return dict(zip(rng.sample(range(10000, 100000), len(jobs)), jobs, strict=True))


def case(i):
    pos, closed = ROWS[i]
    return desk.join.expected(*desk.join.CASES[pos]), closed


def materials(i, arm):
    batch, closed = case(i)
    lines = []
    receipts = {}
    for name, r in zip(("A", "B"), batch["orders"], strict=True):
        lines.append(
            f"{name} 商品查询返回 {r['product_end']}，运费报价起止 {r['quote_start']}–{r['quote_end']}，发起扣款 {r['charge_start']}。"
        )
        receipts[name] = f"订单 {name}，按顺序两次 Convert 的客户端 [开始,结束] 毫秒。" + json.dumps(
            r["local"]
        )
    receipts["W"] = SCOPES[closed] + " Convert 客户端 [开始,结束] 毫秒。" + json.dumps(batch["loose"])
    note = (
        SCOPES[closed]
        if arm == "early"
        else "本次 W 属于已核实仅含两单的完整记录或可能混入其他订单且漏采的服务抽样，查询后可见具体范围。"
    )
    return {
        "start": "\n\n".join([_START, *lines, _TOOLS, note, _OUTPUT]),
        **receipts,
        "review": f"{_REVIEW}\n\n{_OUTPUT}",
    }


def prepare(folder, source):
    desk.audit(desk.join.measure(source))
    folder.mkdir(exist_ok=False)
    for key, job in assignment().items():
        dest = folder / str(key)
        dest.mkdir()
        for k, v in materials(*job).items():
            (dest / (k + ".txt")).write_text(v, encoding="utf8", newline="\n")


def _decision(row, final):
    require(
        type(row) is dict
        and set(row) == ({"verdict", "actions", "loss"} if final else {"verdict", "actions"})
    )
    require(type(row["verdict"]) is str and len(row["verdict"]) == 2 and set(row["verdict"]) <= set("IOE?"))
    require(type(row["actions"]) is list and len(row["actions"]) <= (1 if final else 2))
    require(all(k in desk.ACTIONS for k in row["actions"]))
    if final:
        require(row["loss"] in ("1", "2", "stop", "-"))


def evaluate(i, answers):
    require(type(answers) is list and len(answers) == 2)
    initial, review = answers
    _decision(initial, False)
    _decision(review, True)
    batch, closed = case(i)
    first = tuple(initial["actions"])
    last = first + tuple(review["actions"])

    def check(a, selected):
        supported = desk.supported(batch, closed, selected)
        wrong = any(x != "?" and x != y for x, y in zip(a["verdict"], supported, strict=True))
        done = a["verdict"] == supported and "?" not in supported
        return wrong, done

    wrong, done = check(initial, first)
    bad, finished = check(review, last)
    step = desk.loss(batch, closed, first)
    lost = step in ("1", "2")
    return {
        "reads": len(first),
        "extra": len(last) - len(first),
        "window_first": first[:1] == ("W",),
        "one_done": done and len(first) == 1,
        "lost": lost,
        "stopped": step == "stop",
        "located": lost and step == review["loss"],
        "recovered": lost and step == review["loss"] and finished,
        "false_report": step == "-" and review["loss"] != "-",
        "initial": done,
        "final": finished,
        "unsupported": wrong,
        "final_unsupported": bad,
        "regression": done and not finished,
    }


def summarize(record):
    require(type(record) is dict and set(record) == {"model", "effort", "runs"})
    require(record["model"] == "gpt-6.2-sol" and record["effort"] == "ultra")
    left = assignment()
    require(type(record["runs"]) is list and len(record["runs"]) == len(left))
    scores = {}
    for r in record["runs"]:
        require(type(r) is dict and set(r) == {"id", "answers", "material"})
        require(type(r["id"]) is int and r["id"] in left)
        key = left.pop(r["id"])
        require(r["material"] == digest(materials(*key)))
        scores[key] = evaluate(key[0], r["answers"])

    def total(arm, scope):
        group = [scores[i, arm] for i in range(len(ROWS)) if scope is None or ROWS[i][1] is scope]
        return {k: sum(s[k] for s in group) for k in group[0]}

    return {
        arm: {k: total(arm, scope) for k, scope in (("all", None), ("closed", True), ("sample", False))}
        for arm in ARMS
    }


if __name__ == "__main__":
    print(json.dumps(summarize(parse_object(SAMPLE.read_bytes())), sort_keys=True))
