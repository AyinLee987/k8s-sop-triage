"""R205. Supply masked or numeric copies of the same evidence index."""

from random import Random

from scripts import history_cross as x
from scripts import history_quota as q

h, require, ROOT = x.h, x.require, x.ROOT
SEED = 2026123205
MASK = "已遮盖"
SCOPE = """附页是原调查工具回包的摘录，依照次因原序号列出，供核对，不是作者主张，不计作答卷内容或可引用的原句。轮次是该次调查中最早可见轮。两版上限来自 ReplicaSet 模板，旧版零副本，新版一个副本。按名称匹配的 Pod 不等于核实了 UID。计数是短窗口的 Pod 汇总，不能分给具体容器或请求，未确认与用户采样同步。无记录或遮盖不表示零或未发生。"""


def appendix(records, slot, arm):
    require(arm in ("M", "V"))
    out = []

    def show(v):
        return v if arm == "V" else MASK

    for name, rec in sorted(records.items()):
        s, i = name.split(".")
        if s != slot:
            continue
        item = {"原序号": int(i)}
        a = rec["version"]
        b = rec["metric"]
        if a:
            item["两版"] = {
                "可见轮": a["at"][2],
                "顺序依据": "相邻修订号" if a["ordering"] == "revision" else "创建先后",
                "容器": "同名 server"
                if a["container"] == "server"
                else "仅第一个，名称未核实",
                "原CPU上限毫核": show(a["old_m"]),
                "新CPU上限毫核": show(a["new_m"]),
            }
        if b:
            item["Pod指标"] = {
                "可见轮": b["at"][2],
                "请求窗口秒": b["window"],
                "限流周期": show(b["hit"]),
                "可运行周期": show(b["total"]),
            }
        if a and b:
            item["新版与指标Pod名称对应"] = rec["name_link"]
        out.append(item)
    require(bool(out))
    return out


def plan(records):
    slots = sorted({k.split(".")[0] for k in records})
    jobs = []
    rng = Random(SEED)
    for r in (1, 2):
        batch = []
        for s in slots:
            batch.append([s, "M", r])
            if appendix(records, s, "M") != appendix(records, s, "V"):
                batch.append([s, "V", r])
        rng.shuffle(batch)
        jobs.extend(batch)
    require(len(jobs) <= 60)
    return x.live.numbered(jobs)


def prepare(prior):
    x.edit.audit.verify(x.task.archive_check.ROOT, prior, 196)
    papers = x.task.archive()
    records = h.get(ROOT / "HOLMES_QUOTA.json")
    require(records == q.collect())
    jobs = plan(records)
    prompts = {}
    for k, (s, a, _) in jobs.items():
        p = papers[s]
        page = appendix(records, s, a)
        require([v["原序号"] for v in page] == x.edit.secondaries(p))
        prompts[k] = x.task.prompt(p, "open") + "\n" + SCOPE + "\n" + h.encode(page)
        h.safe(prompts[k])

    def decode(k, result):
        return x.task.inspect(papers[jobs[k][0]], "open", result)

    return x.live.Stage(h.EDITOR, x.task.SHAPE, jobs, prompts, decode)
