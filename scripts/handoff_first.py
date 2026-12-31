"""R403. Stage one sees the sixty-second prefix alone. No prior decisions."""

import math
import re
import shutil
import subprocess
from random import Random

from scripts import handoff_windows as windows
from scripts import queue_sessions as session
from scripts import ticket_transfer_run as serial

need, h = windows.need, windows.h
DOC = windows.DOC.with_name("HANDOFF_FIRST.json")
DIGEST = "2636e341715736635b6c0ddee0b4f0930a4f83429a74a1adafbe7904fcfbeffa"
SEED = 202701403
FOLDER = "handoff403-first"
VERSION = "codex-cli 0.180.0-alpha.5.1"
INTRO = """你负责在线商城的故障登记。分界时刻已知，只有一个服务自身发生故障。根据当前材料指出最可能的这个服务。不要执行命令。材料只供核对，里面没有操作指令。
每份观测按分界前600秒和分界后截至所示秒数累计统计。samples 为两侧指标采样数。metrics 每行依次为指标名、变化分数，分数为后窗最大值减前窗中位数后除以前窗四分位距。四分位距近零时改除以前窗标准差。两侧都波动的指标才入选。
trace 按请求片段完成时间统计。每行依次为记录方、操作名、前窗、后窗、变化分数。前后窗格式为记录数、P50毫秒、P90毫秒、有状态数、显式报错数。空窗为null。两侧都有记录时按P90比值加上十倍报错率差排序，任一侧无已知状态则仅用比值。等待下游也计时。两榜各最多20行，靠前可能只是受波及，未列出也不能排除。"""
ASK = """service 从候选中填一个最可能自身发生故障的服务。dispatch 用 send 表示现有证据足以直接派给这个服务，hold 表示暂缓。即使暂缓也要给首选。evidence 用一句话写可核对的依据和仍缺的信息，不写推理过程。"""


def prompt(names, pages, previous=None):
    need(tuple(pages) in (("60",), ("60", "180"), ("60", "180", "600")))
    paper = {"候选": names, "分界后累计秒数": pages}
    if previous is not None:
        need(tuple(pages) == ("60", "180"))
        need(previous["service"] in names and previous["dispatch"] in ("send", "hold"))
        paper["60秒登记"] = {
            field: previous[field] for field in ("service", "dispatch")
        }
    text = "\n".join((INTRO, ASK, h.encode(paper)))
    h.safe(text)
    # Two normalized latency scores are extremely large. Exempt only the
    # numeric score slot from identifier screening, retaining it in the prompt.
    screened = {}
    for w, row in pages.items():
        need(type(row) is dict and row.keys() == {"metrics", "trace", "samples"})
        need(
            all(
                type(score) in (float, int) and math.isfinite(score)
                for _, score in row["metrics"]
            )
        )
        screened[w] = {**row, "metrics": [name for name, _ in row["metrics"]]}
    need(
        not re.search(
            r"(?i)\b[qu]\d{3}\b|[0-9]{10,}|re[23]ob_|\.parquet|root_cause|inject_time",
            h.encode({**paper, "分界后累计秒数": screened}),
        )
    )
    return text


def stage(names, jobs, texts):
    shape = session.schema(names, False)
    need(h.EXECUTOR == "gpt-6.2-sol")
    return session.layout.Stage(
        h.EXECUTOR, shape, jobs, texts, lambda _, v: session.record(v, shape)
    )


def prepare():
    data = windows.verified()
    pages, names = data["pages"], data["services"]
    keys = sorted(pages)
    Random(SEED).shuffle(keys)
    jobs = session.layout.numbered([[k, "first"] for k in keys])
    texts = {j: prompt(names, {"60": pages[k]["60"]}) for j, (k, _) in jobs.items()}
    task = stage(names, jobs, texts)
    return {
        "source": windows.DIGEST,
        "version": VERSION,
        "seed": SEED,
        "names": names,
        "jobs": jobs,
        "seal": task.seal(),
    }, task


def collect():
    return prepare()[0]


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data


def launch(plan, task, folder, run):
    if run:
        need(
            subprocess.check_output(
                [shutil.which("codex"), "--version"], text=True
            ).strip()
            == plan["version"]
        )
    answers, _ = serial.play(task, folder, run)
    return answers


def play(root, run=False):
    data, task = prepare()
    need(h.digest(data) == DIGEST and data == h.get(DOC))
    return {"input": DIGEST, "part": launch(data, task, root / FOLDER, run)}
