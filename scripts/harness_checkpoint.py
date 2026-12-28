"""Render the core Harness transfer decisions from checked-in outcomes, without model calls."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "docs"


def cluster_observation(folder):
    # The standalone -I -S invocation needs the in-tree, stdlib-only assessor.
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.cart_liveness_trial import evaluate
    finally:
        if not __package__:
            sys.path.pop(0)
    evidence = json.loads((folder / "CART_LIVENESS.json").read_text(encoding="utf8"))
    result = evaluate(evidence)
    if not result["supported"] or any(
        p["extra"] or p["multiple_reads"] for p in result["calls"]["phases"]
    ):
        raise ValueError("check business and probe evidence before rendering")
    probes = sum(x["observed"] for x in result["probes"]["windows"])
    a, b, c = result["calls"]["phases"]
    return (
        f"真实集群里，延后购物车读取 Redis 的回包，GetCart 中位耗时从 {a['median']:.2f} ms "
        f"升到 {b['median']:.2f} ms，撤销后回到 {c['median']:.2f} ms。每段 {a['n']} 次。"
        f"购物车和 Redis 的 {probes} 次直连存活探测均成功且未超过 100 ms。"
    )


def recommendation_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.nested_probe import analyze
    finally:
        if not __package__:
            sys.path.pop(0)
    raw = json.loads((folder / "NESTED_PROBE.json").read_text(encoding="utf8"))
    result = analyze(raw)
    n = result["planned"]
    scores = result["scores"]
    if result["valid"] != n or scores["both"]["all_matched"] != n:
        raise ValueError("recheck linked timings before rendering")
    a, b = result["contrast_ms"]
    return (
        f"两笔推荐请求在服务端分别耗时 {a[1]:.1f} 和 {b[1]:.1f} ms。"
        f"其中查目录分别用去 {a[2]:.1f} 和 {b[2]:.1f} ms。"
        "第二笔的等待发生在目录返回后。\n\n"
        f"[另 {n} 笔集群对照](HARNESS_TRANSFER.md#第五十六轮结果)中，"
        f"把推荐服务端长耗时直接归给目录会多报 {scores['proxy']['false_positive']} 笔。"
        f"按同一笔请求的三处计时，规则能分清 {scores['both']['all_matched']}/{n} 笔的等待区间。"
        "实验使用临时追踪和受控等待，不能据此确认现场故障机制。"
    )


def nested_choices(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.nested_outcomes import summarize
    finally:
        if not __package__:
            sys.path.pop(0)
    rows = load(folder, "NESTED_DECISIONS", ("request", "link"), 16)
    all_rows = summarize(rows)["all"]
    if (
        all_rows["clean"] != len(rows)
        or all_rows["second_exact"] != len(rows)
        or all_rows["regressed"]
        or all_rows["false_alarm"]
    ):
        raise ValueError("recheck self-review before rendering")
    return (
        f"[Sol 两次交卷](HARNESS_TRANSFER.md#第五十七轮结果)用其中 8 笔做配对。"
        f"有新证据可定的 {all_rows['newly_resolvable']} 笔中，"
        f"{all_rows['clean_resolution']} 笔从未定补到正确。"
        f"{len(rows)} 个会话都未观察到明确错判，无法估算自主纠错率。"
    )


def load(folder, name, unique, size):
    with (folder / f"{name}.csv").open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != size or len({tuple(r[k] for k in unique) for r in rows}) != size:
        raise ValueError(f"check row identity: {name}")
    return rows


def frac(flags):
    hits = list(flags)
    if not hits:
        raise ValueError("empty comparison")
    return f"{sum(hits)}/{len(hits)}"


def checkpoint(folder=ROOT):
    with (folder / "HARNESS_DECISIONS.csv").open(encoding="utf8", newline="") as stream:
        old = [r for r in csv.DictReader(stream) if r["phase"] == "transfer"]
    keys = {(r["report"], r["rep"], r["arm"]) for r in old}
    if (
        len(keys) != 12
        or len(old) != 12
        or {k[-1] for k in keys} != {"base", "candidate"}
    ):
        raise ValueError("missing transfer rows")
    edits = load(folder, "HARNESS_ABLATION", ("case", "rep"), 6)
    for row in edits:
        if not all((row["case"], row["rep"], a) in keys for a in ("base", "candidate")):
            raise ValueError("transfer cases unpaired")
    steps = load(folder, "P0_STEPS", ("case", "arm"), 16)
    by_case = {}
    for r in steps:
        by_case.setdefault(r["case"], {})[r["arm"]] = r
    if len(by_case) != 4 or any(set(row) != set("ABCD") for row in by_case.values()):
        raise ValueError("missing step comparison")
    paired = [arms for arms in by_case.values() if arms["D"]["hint"]]
    veto = load(folder, "FV_REMOVAL_VETO", ("case", "author", "slot"), 9)
    seats = load(folder, "P0_QUERY_BUDGET", ("sample", "free", "first", "second"), 117)
    judged = load(folder, "CATALOG_RECHECK", ("case", "arm", "pass"), 48)
    early = load(folder, "LOG_SOURCE_CLAIMS", ("case",), 24)
    retrieved = load(folder, "HANDOFF_EVIDENCE", ("case", "arm"), 32)

    def matches(a):
        return frac(r["exact"] == "1" for r in old if r["arm"] == a)

    def experiment(a):
        return frac(r[a] == r["expected"] for r in edits)

    def exits(label):
        return frac(
            r[a] == "1" for r in veto if r["label"] == label for a in ("path1", "path2")
        )

    def recall(a):
        return frac(r["both"] == "1" for r in retrieved if r["arm"] == a)

    true_delete = Counter(
        (r["case"], r["lib_split"]) for r in edits if r["lib_split"] != r["expected"]
    )
    if true_delete != Counter({("FL04-r2", "3"): 1}):
        raise ValueError("recheck the true frontend deletion before rendering")
    return f"""# 排障 Agent 自纠进度

**目前保留原 SOP。** 自动改写仍可能删掉一个真实故障。下表复算本项目对 [Harness²](https://github.com/google-research/harness2) 工作流的适配，原论文任务和模型训练不在范围内。

| 试过的做法 | 观察到的结果 | 决定 |
|---|---|---|
| 对照轨迹，提示重看某一步 | [三份有配对的调查](P0_STEPS.csv)中，按提示首查 {frac(r["C"]["first"] == "1" for r in paired)}，四组最终动作相同 {frac(len({r[a]["move"] for a in "ABCD"}) == 1 for r in paired)} | 查证顺序改变不能算改对 |
| 通用编辑与专项编辑合稿 | [换到其他稿](HARNESS_DECISIONS.csv)后，普通复核动作正确 {matches("base")}，候选流程 {matches("candidate")} | 这版不采用 |
| 存反思，允许下次按需查阅 | [分工加经验库](HARNESS_ABLATION.csv)动作正确 {experiment("lib_split")}，普通 {experiment("base")}。仍有一次移走真实前端限流 | 保留候选，不发布 |
| 用旧案检查回退 | [核对独立异常源](FV_REMOVAL_VETO.csv)移走多报 {exits("extra")}，误移真因 {exits("cause")}，也移走了 {exits("unknown")} 个归属未定的条目 | 待查线索必须另存 |

### 能找到哪一步出问题吗

- [受控两次取证](P0_QUERY_BUDGET.md)里，自主选择时 {frac(r["actual"] == "none" for r in seats if r["free"] == "1")} 没有出现可定位的失败。指定首查后有 {sum(r["actual"] == "submit" for r in seats)} 次错误能定位到交卷，一次重新引入已排除的解释，一次没用上新反证。只能据此区分错误类型。
- [原始调查](LOG_SOURCE_CLAIMS.csv)中，拿到来源可核的日志后、交卷前还有文字说明的仅 {frac(int(r["interim_after_page"]) > 0 for r in early)}。没写判断的轮次不能当成判断正确。
- [重新交班](CATALOG_RECHECK.csv)只给两页日志时，{frac(r["valid"] == "1" and r["confirmed"] == "-" for r in judged)} 次没有确认任何根因。[两页检索](HANDOFF_EVIDENCE.md)改用原稿关键词加来源区分，能找到配置和运行表现的稿子从 {recall("B")} 变成 {recall("D")}，仍缺少将两页可靠关联的依据。

### 探针正常，能排除业务变慢吗

{cluster_observation(folder)}两路探测都绕过了增加等待的位置。这个[单 Pod 实验](HARNESS_TRANSFER.md#第五十一轮结果)说明排障时还需核实实际调用，未测试 V4 原有网络故障的端点识别率。

### 推荐服务响应慢，能直接归给商品目录吗

{recommendation_observation(folder)}

{nested_choices(folder)}

各行分母包括同题重复。动作、证据覆盖和整题得分不能相加。上表是公开账表复算，不能代替核对私有证据。[分轮方法和限制](HARNESS_TRANSFER.md)保留了样本选择及未达标结果。

在仓库根目录运行 `python -B -I -S scripts/harness_checkpoint.py --check` 即可离线核对本页，不需要集群、模型或原始日志。
"""


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check", action="store_true")
    args = cli.parse_args()
    text = checkpoint()
    if args.check:
        if text != (ROOT / "HARNESS_CHECKPOINT.md").read_text(encoding="utf8"):
            cli.error("stale checkpoint")
        print("OK")
    else:
        sys.stdout.reconfigure(encoding="utf8")
        print(text, end="")


if __name__ == "__main__":
    main()
