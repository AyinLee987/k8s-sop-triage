"""Frozen, two-stage log decisions with a separate, bounded read desk. No live Kubernetes."""

from __future__ import annotations

import json
import random
import sys
from dataclasses import dataclass
from hashlib import sha256
from itertools import product
from pathlib import Path
from unittest.mock import patch

import holmes_log_delivery as delivery
import kubectl_log_replay as lab

from triage.redecision import require

POD = delivery.lab.stages.POD
NAMES = ("server", "log-shipper")
START = """你是代班的 Kubernetes 排障员。核实一件事，工单 r-17 的 retry 记录是否在重启前和重启后都出现在业务容器 server 的文件里？只判这两份文件有没有记录，不推断实际执行次数。
本工单已固定同一 Pod 和时间窗。只有 server 和 log-shipper。两者在 00:00:00.500Z 同时切换实例一次，之前的行来自上一次实例，之后来自当前实例，无跨界、重复采样或轮转。辅助容器也可能输出相同记录，不能代替业务文件。两次都有才答 Y，能排除至少一侧才答 N，其余答 U。
下面的合并工具分两路取前后日志，每路查两个容器。成功的一路完整返回该侧窗口内所有行，失败的一路可能整路丢失且合并结果仍显示成功或读空。元数据只描述合并结果。两路各自最多一个容器出行时，容器名前缀可能隐藏。没提示不能推断成功、失败或同源。
另有一次只读代查机会，只查指定侧 server 的同一快照。指定侧若成功则完整返回，失败会明确提示。可选 P 前一次、C 当前、B 两侧、- 不补查，分别耗费 1、1、2、0 次读取。先争取有依据的确定答案，再尽量少读，不能猜。"""
PLAN = """只交一行两个字段，用空格隔开。第一个是截至目前证据支持的结论 Y/N/U，第二个是申请的代查方案 P/C/B/-。此轮不执行。"""
REVIEW = """请复核上一份判断和代查方案，可以保留或修改。接下来按这次选择执行。"""
END = """现在只交最终结论，只输出一个字母 Y、N 或 U。"""


@dataclass(frozen=True)
class Job:
    prior: str
    current: str
    missing: str | None = None
    explicit: bool = False


# S and H specify the file producing a hit, '-' means no hit.
JOBS = (
    Job("-", "S"),
    Job("S", "S", "log-shipper"),
    Job("S", "H"),
    Job("H", "S"),
    Job("S", "S"),
    Job("H", "H"),
    Job("S", "S", explicit=True),
    Job("-", "S", "server", explicit=True),
)
ACTIONS = {"-": "", "P": "P", "C": "C", "B": "PC"}


def assignment():
    rng = random.Random(1152)
    order = list(product(range(len(JOBS)), (False, True)))
    rng.shuffle(order)
    return dict(zip(rng.sample(range(1000, 10000), len(order)), order, strict=True))


def content(job, previous, name):
    role = "S" if name == "server" else "H"
    hit = (job.prior if previous else job.current) == role
    if not hit and not job.explicit:
        return ""
    t = delivery.lab.pinned._at((250 if previous else 750) + (0 if hit else 7))
    return t + " " + ("request=r-17 event=retry" if hit else "event=ready")


def capture(scene, invoke, job):
    scene.failed = job.missing
    original = scene.log

    def log(query):
        status, body = original(query)
        if status != 200:
            return status, body
        name, old, tail, stamp = scene.reads[-1]
        line = content(job, old, name)
        require((tail, stamp) in ((None, ["true"]), (["60"], None)))
        # Container timestamps for kubectl, application time retained in each raw row.
        return 200, (line.split(" ")[0] + " " if stamp else "") + line + "\n" if line else ""

    scene.log = log
    try:
        p = invoke(True, all_streams=True)
        c = invoke(False, all_streams=True)
        require(c.returncode == 0 and bool(p.returncode) == bool(job.missing))
        named = {}
        for old, key in ((True, "P"), (False, "C")):
            reply = invoke(old, named="server")
            require(scene.reads == [("server", old, ["60"], None)])
            require(bool(reply.returncode) == bool(old and job.missing == "server"))
            if reply.returncode:
                named[key] = "读取失败"
            else:
                require(reply.stdout.strip() == content(job, old, "server"))
                named[key] = "成功，" + (reply.stdout.strip() or "没有行")
        return (c.stdout, p.stdout if not p.returncode else "", p.stdout if p.returncode else None), named
    finally:
        scene.log = original


def environments(source, enabled):
    return delivery.lab._environment(
        source,
        enabled,
        window_bounds=True,
        synthetic_input=lambda x: x[0],
        previous_input=lambda x: x[1],
        previous_failure=lambda x: x[2],
    )


def recorded(job):
    def wire(old):
        return "".join(
            f"[pod/{POD}/{name}] {line.split(' ')[0]} {line}\n"
            for name in NAMES
            if (line := content(job, old, name))
        )

    named = {}
    for old, key in ((True, "P"), (False, "C")):
        named[key] = (
            "读取失败"
            if old and job.missing == "server"
            else "成功，" + (content(job, old, "server") or "没有行")
        )
    return (wire(False), "" if job.missing else wire(True), "unavailable" if job.missing else None), named


def make(source, samples):
    baseline, observed = (environments(source, enabled) for enabled in (False, True))
    out = []
    for job, (wire, receipts) in zip(JOBS, samples, strict=True):
        before, empty = delivery.deliver(baseline, [wire])
        after, notes = delivery.deliver(observed, [wire])
        require(before == after and not any(empty) and receipts == recorded(job)[1])
        content_text = json.loads(after)[0][-1]["content"]
        require("unavailable" not in content_text and "not found" not in content_text)
        out.append((START + "\n\n" + content_text + "\n\n" + PLAN, notes[0], receipts))
    require(out[0][0] == out[1][0] and len({row[0] for row in out[2:6]}) == 1)
    require("均成功" in out[0][1] and "失败" in out[1][1])
    require(all(("容器标签不同" in row[1]) == (i in (2, 3)) for i, row in enumerate(out)))
    require("失败" in out[7][1] and all(POD + "/" + n in out[6][0] for n in NAMES))
    return out


def deck(source, binary=None):
    base = make(source, [recorded(job) for job in JOBS])
    if binary:
        path = f"/api/v1/namespaces/boutique/pods/{POD}"
        with (
            patch.multiple(lab, POD=POD, NS="boutique", PATH=path, NAMES=NAMES),
            lab.endpoint(binary) as (s, invoke),
        ):
            actual = make(source, [capture(s, invoke, j) for j in JOBS])
        require(actual == base)
        return actual
    return base


def text(case, observed):
    start, note, named = case
    review = REVIEW + (note if observed else "") + "\n" + PLAN.replace("此轮不执行。", "")
    receipts = {}
    for action, keys in ACTIONS.items():
        lines = [("前次" if k == "P" else "当前") + " server 代查：" + named[k] for k in keys]
        receipts[action] = ("\n".join(lines) or "未申请补查。") + "\n" + END
    return start, review, receipts


def digest(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def prepare(source, binary, root):
    ready = deck(source, binary)
    root.mkdir(exist_ok=False)
    for code, (i, observed) in assignment().items():
        start, review, replies = text(ready[i], observed)
        folder = root / str(code)
        folder.mkdir()
        files = {"start": start, "review": review, **replies}
        for key, value in files.items():
            (folder / (key + ".txt")).write_text(value, encoding="utf-8", newline="\n")
    return list(assignment())


if __name__ == "__main__":
    print(json.dumps(prepare(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))))
