"""Run eight fixed, offline evidence comparisons and produce one self-contained report."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(1, str(ROOT / "tests"))

from sop_policy_replay import ARMS_FOR, example, run

CASES = {
    "selector": (
        "请求走 Service/api",
        "选择器指向不存在的标签",
        "两台 API Pod 均已就绪，但没有 Pod 匹配 app=api-v2。报障明确指向这个服务，复核可以给出具体配置问题。",
    ),
    "route_unknown": (
        "未说明请求路径",
        "配置有问题，能归因给这次请求吗",
        "集群回包和上一例相同。只有“API 请求失败”这句话，无法确认请求经过 Service/api，先核对目标地址和端口。",
    ),
    "direct_pod": (
        "绕过 Service",
        "直连 Pod 时，路由异常不能解释报障",
        "保留原答只表示这条规则没有依据改写。直连失败仍待排查，“未发现故障”也可能是误判。",
    ),
    "missing_owner": (
        "切片缺少归属",
        "没有证据证明空切片属于这个 Service",
        "报障路径明确，但缺少切片所属对象的证据。程序保留原答，不自动补齐缺少的身份信息。",
    ),
    "startup": (
        "启动命令有误",
        "上次退出日志印证了错误的模块名",
        "模型预设回答“无故障”。原流程已把它降为待核对。启用复核后，命令和同一 Pod 的失败信息一起指向 worker。",
    ),
    "startup_gap": (
        "启动日志矛盾",
        "有互相矛盾的日志时不自动归因",
        "日志还出现了 worker 已启动的说法，证据存在冲突，两个策略都保留待核对。",
    ),
    "both_seen": (
        "反证已经读到",
        "两代 API 同时认证失败",
        "模型把问题归给密钥轮换。两代副本在同一时段都报认证错误，不能断言只有新副本失败。复核已读证据即可发现问题。",
    ),
    "one_hidden": (
        "还差一次补查",
        "多查一台旧副本会改变结论吗",
        "原调查只读到一台没有同期报错的旧副本。允许补查时，另一台的日志提供了反证。仍然不能确定 Redis 认证失败的最终原因。",
    ),
}
GROUPS = {"selector": "API 路由", "startup": "Worker 启动", "both_seen": "Redis 认证"}
LABEL = {
    "code": "原代码 SOP",
    "code-api-service": "核对请求路径",
    "code-startup": "核对启动证据",
    "code-redis-review": "只复核已读日志",
    "code-redis-read": "允许再查一台",
}
STATUS = {"no_fault_found": "未发现故障", "undetermined": "待核对", "root_cause_found": "给出具体归因"}
STYLES = """*{box-sizing:border-box} :root{color-scheme:light;--ink:#142f38;--muted:#465f66;--paper:#f4f7f6;--edge:#cedcda;--green:#006354}
body{margin:0;color:var(--ink);background:var(--paper);font:16px/1.7 system-ui,"Microsoft YaHei",sans-serif}
.frame{max-width:1220px;padding:30px 36px;margin:auto}
header{background:#12343a;color:#fff;border-top:5px solid #65dfc1}
header .frame{display:flex;justify-content:space-between;align-items:center;gap:24px}
header p{color:#d0e8e4;max-width:760px;margin:6px 0 0}
h1,h2,h3,p{margin:0} h1{font-size:clamp(25px,3.1vw,36px);line-height:1.34;letter-spacing:.02em}
b.eyebrow{display:block;color:#88e4ca;font:600 13px/2.3 system-ui;letter-spacing:.09em}
.totals{white-space:nowrap;font-size:15px;color:#c8ebdf}
.totals b{font-size:24px;color:white}
.layout{display:grid;grid-template-columns:243px minmax(0,1fr);gap:36px}
nav{display:flex;flex-direction:column;gap:4px}
nav a{display:flex;align-items:baseline;gap:12px;color:#234750;text-decoration:none;padding:10px 12px;border-radius:7px;border-left:4px solid transparent}
nav a span{font:600 13px ui-monospace,monospace}
nav a:hover{background:#e5eeeb}
:focus-visible{outline:3px solid #e68e28;outline-offset:3px}
nav b{margin:10px 0 0 16px;color:var(--muted);font-size:13px;letter-spacing:.09em}
section{margin-bottom:36px;scroll-margin:18px;overflow-wrap:anywhere}
.kicker{font-size:14px;color:var(--green);font-weight:bold;letter-spacing:.05em}
h2{line-height:1.4;margin:4px 0 12px;font-size:clamp(21px,2.3vw,29px)}
.symptom{margin-bottom:14px;font-size:15px;color:var(--muted)}
.takeaway{background:#e3f2ed;border-left:4px solid #258373;padding:14px 18px;border-radius:0 8px 8px 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));gap:14px;margin:20px 0}
article{border:1px solid var(--edge);background:white;border-radius:12px;padding:16px;display:flex;flex-direction:column;gap:9px}
article:last-child{border-color:#70af9e}
article h3{font-size:17px} code{font:14px/1.6 ui-monospace,Consolas,monospace;color:var(--muted)}
.state{font-size:14px;font-weight:650;width:max-content;border-radius:4px;padding:2px 9px;background:#e6eef3;color:#304e60}
.root_cause_found{background:#e1f2ed;color:#005a4d}
.undetermined{background:#fff1d3;color:#80500a}
.target{font:600 16px/1.5 ui-monospace,Consolas,monospace}
.counts{margin-top:auto;padding-top:12px;border-top:1px solid #dce6e3;font-size:14px;color:var(--muted);font-variant-numeric:tabular-nums}
.evidence{padding:18px;border:1px solid var(--edge);background:#fff;border-radius:12px}
.evidence h3{font-size:17px;margin:0 0 8px}
ul{margin:0 0 8px;padding-left:22px}li+li{margin-top:4px}
.foot,details{color:var(--muted);font-size:14px;margin-top:16px}
summary{cursor:pointer;color:#154c53;font-weight:bold}
details p{margin-top:7px}
@supports selector(main:has(:target)){@media screen{
main:has(section:target) section:not(:target),main:not(:has(section:target)) section:not(:first-child){display:none}
body:not(:has(section:target)) nav a:first-of-type{color:#064e45;border-color:#167669;background:#dcece7;font-weight:bold}
}}
@media(max-width:850px){.frame{padding:20px 16px}header .frame{display:block}.totals{margin-top:10px}.layout{grid-template-columns:1fr;gap:20px}nav{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:3px}nav b{grid-column:1/-1}nav a{font-size:14px;padding:8px;gap:5px}nav a span{font-size:11px}}
@media print{nav,.totals{display:none}.layout{display:block}section{break-before:page}section:first-child{break-before:auto}article,.evidence{break-inside:avoid}header,header p,b.eyebrow{color:black;background:white}.frame{padding:10px}}
"""


def _card(arm, row, reads):
    d = row["diagnosis"]
    obj = d.get("object") or {}
    target = escape(f"{obj['kind']}/{obj['name']}") if obj else ""
    cause = escape(d["cause"])
    if cause == "unsupported original claim":
        cause = "预设判断将问题归给 Redis 认证密钥。"
    budget = row["budget"]
    state = d["status"]
    return f"""<article><div><h3>{LABEL[arm]}</h3><code>{arm}</code></div>
    <span class="state {state}">{STATUS[state]}</span><div class="target">{target}</div>
    <p>{cause}</p><div class="counts">模型 {budget["model_calls"]} 次 · 工具 {budget["tool_calls"]} 次 · 读取 {len(reads)} 次</div></article>"""


def _section(case, n):
    _, headline, conclusion = CASES[case]
    _, symptom, _ = example(case)
    cards = []
    proof = []
    unknowns = []
    audit = []
    for arm in ARMS_FOR[case]:
        row, seen, reads = run(case, arm)
        if arm == "code":
            original = seen
            initial = Counter(tuple(r) for r in reads)
        now = Counter(tuple(r) for r in reads)
        extra = list((now - initial).elements())
        if (
            seen != original
            or initial - now
            or len(extra) > 1
            or row["cost_usd"]
            or row["stop_reason"] != "submitted"
        ):
            raise ValueError("unmatched replay")
        if extra:
            [cmd] = extra
            if case != "one_hidden" or arm != "code-redis-read" or "logs" not in cmd:
                raise ValueError("unexpected additional read")
            audit.append("额外读取了 Pod/" + escape(cmd[cmd.index("logs") + 1]) + " 的当前日志，最多 60 行。")
        cards.append(_card(arm, row, reads))
        d = row["diagnosis"]
        proof.extend(d["evidence"])
        if arm == ARMS_FOR[case][-1]:
            unknowns.extend(d["unknowns"])
    evidence = "".join(f"<li><code>{escape(s)}</code></li>" for s in dict.fromkeys(proof))
    gaps = "".join(f"<p>{escape(s)}</p>" for s in dict.fromkeys(unknowns))
    if not evidence:
        evidence = "<li>诊断中没有列出可直接引用的证据。</li>"
    if not audit:
        audit = ["复核没有增加底层读取。"]
    return f"""<section id="{case}" tabindex="-1"><div class="kicker">案例 {n:02d} / 08</div>
    <h2>{headline}</h2><p class="symptom">报障原文　{escape(symptom)}</p>
    <p class="takeaway">{conclusion}</p><div class="cards">{"".join(cards)}</div>
    <div class="evidence"><h3>各次诊断引用的证据</h3><ul>{evidence}</ul>
    <p>{" ".join(audit)}</p>{gaps}</div>
    <details><summary>如何理解次数和结论</summary>
    <p>每张卡片都是单独运行的结果。模型收到的消息逐条相同，答复由脚本给定。一次工具调用可能包含多次底层读取，例如核对 Service 与端点切片。显示的读取数包含这些请求。</p>
    <p>这里用合成数据检验纠错规则。保持原答不代表原答正确，给出具体归因也不代表已经验证生产请求。</p></details>
    <p class="foot">使用代码 SOP 的正式诊断函数。没有连接集群、调用付费模型或执行修复。</p></section>"""


def render():
    nav = []
    pages = []
    style = STYLES
    for i, (case, (title, _, _)) in enumerate(CASES.items(), 1):
        if case in GROUPS:
            nav.append(f"<b>{GROUPS[case]}</b>")
        nav.append(f'<a href="#{case}"><span>{i:02d}</span>{title}</a>')
        pages.append(_section(case, i))
        style += (
            f'body:has(#{case}:target) nav a[href="#{case}"]'
            + "{color:#064e45;border-color:#167669;background:#dcece7;font-weight:bold}"
        )
    count = sum(map(len, ARMS_FOR.values()))
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>自排障回放 · 哪一步改变了判断</title><style>{style}</style></head>
<body><header><div class="frame"><div><b class="eyebrow">代码 SOP　/　离线实验</b>
<h1>哪一步改变了排障判断？</h1><p>选择一个场景，比较同一份模型答复在不同复核策略下的结果。</p></div>
<div class="totals"><b>{len(CASES)}</b> 个合成场景　<b>{count}</b> 次诊断</div></div></header>
<div class="frame layout"><nav aria-label="合成案例">{"".join(nav)}</nav><main>{"".join(pages)}</main></div></body></html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.out.suffix.lower() != ".html":
        parser.error("use a new .html path")
    text = render()
    try:
        with args.out.open("x", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except FileExistsError:
        parser.error("output already exists")
    return 0


if __name__ == "__main__":
    sys.exit(main())
