"""Aggregate-only notes for the synthetic query exercise."""

from .policy import POLICIES

ARM = {
    "moving": "只查最近一段",
    "wider": "扩大到查询时刻",
    "fixed": "重查原观测时段",
    "checkout": "原时段查下单",
    "split": "原时段分两半",
    "slow": "原时段筛慢请求",
    "adaptive": "按返回情况补查",
}
SCOPE = {"all": "全部完成行", "slow": "慢请求", "checkout": "下单", "slow_other": "其他接口的慢请求"}
ANSWER = {"yes": "支持", "no": "反驳", "unknown": "未知"}


def _calls(numbers):
    return "、".join(f"#{i}" for i in numbers) or "无"


def _case(name, item):
    path = item["paths"]["adaptive"]
    data = item["adaptive_evidence"]
    initial = item["initial"]
    lines = [
        f"### {name}",
        "",
        (
            f"初始监控记录 {item['requests']} 笔，慢请求 {item['slow']} 笔。"
            f"仅靠摘要，慢下单范围为 {initial['low']} 至 {initial['high']} 笔。"
        ),
        "",
        "| 调用 | 相对时段（秒） | 内容 | 本页显示/可显示 | 已匹配 | 已匹配慢请求 | 慢下单范围 | 判断 |",
        "|---|---|---|---:|---:|---:|---|---|",
    ]
    for i, step in enumerate(path, 1):
        q, p = step["query"], step["page"]
        window = f"{q['left']} 至 {q['right']}" if q["anchored"] else "最近一段"
        lines.append(
            f"| #{i} | {window} | {SCOPE[q['scope']]} | {p['shown']}/{p['available']} | {step['matched']} | "
            f"{step['matched_slow']} | {step['low']} 至 {step['high']} | {ANSWER[step['decision']]} |"
        )
    lines.append("")
    if data["minimal_supports"]:
        keeping = " 或 ".join(_calls(numbers) for numbers in data["minimal_supports"])
        required = (
            f"其中必须保留 {_calls(data['necessary'])}。" if data["necessary"] else "没有单独一页必不可少。"
        )
        lines.append(f"只保留 {keeping} 就足以得出末次判断。{required}")
    else:
        lines.append("现有证据不足以作出判断。")
    final = path[-1]
    if final["without_ranks"] == "unknown" and final["decision"] != "unknown":
        lines.append("拿掉摘要中的分位数和下单中位数，只保留请求计数与逐笔匹配结果，末次判断会变为未知。")
    lines.extend(
        [
            (
                f"事后对照完整采集，共有 {item['slow_orders']} 笔慢下单。"
                f"若直接以可见慢请求代表全部慢请求，末次判断为{ANSWER[final['naive']]}。"
            ),
            "",
        ]
    )
    return lines


def markdown(result):
    n = result["cases"]
    base, adaptive = (result["summary"][k] for k in ("moving", "adaptive"))
    lines = [
        "# 补查日志能否核实“所有慢请求都是下单”",
        "",
        (
            f"在 {n} 个合成场景中，只查最近一段，复核器能判定 {n - base['unresolved']} 个。"
            f"根据日志返回情况补查后，能判定 {n - adaptive['unresolved']} 个，仍有 {adaptive['unresolved']} 个未知。"
            f"直接以可见慢请求代表监控样本，补查后仍会错判 {adaptive['naive_wrong']} 个。"
        ),
        "",
        (
            "查询策略只收到时长、距监控结束的时间、慢请求总数和各页计数。"
            "所有查询结束后，复核器才逐笔核对样本，结合用户侧摘要计算范围。"
            "完整采集里的真实慢下单数只用于最后评分。"
        ),
        "",
        "## 各种查法",
        "",
        (
            f"所有方法都从相同的一页开始，每个场景最多 {result['budget']} 次查询。"
            "下表为各方法的总消耗，包含首次查询和重复行。匹配按每个场景去重。"
            "末两列分别是用可见慢请求直接推断时的错判数和无法判断数。"
        ),
        "",
        "| 查法 | 调用 | 展示行 | 返回字节 | 匹配慢请求 | 支持 | 反驳 | 未知 | 直接推断错判 | 直接推断未知 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in POLICIES:
        r = result["summary"][arm]
        lines.append(
            f"| {ARM[arm]} | {r['calls']} | {r['shown']} | {r['bytes']} | {r['matched_slow']} | "
            f"{r['supported']} | {r['refuted']} | {r['unresolved']} | {r['naive_wrong']} | {r['naive_unknown']} |"
        )
    lines.extend(
        [
            "",
            "## 成对比较",
            "",
            (
                f"共 {len(result['opposite_pairs'])} 对场景。每对的监控摘要、查询延迟和每页上限相同，判断相反。"
                "两题均能核实才算该对通过。无新增指补查返回的日志正文没有此前未见的行，包含空页。"
                "每次查询仍有独立的元数据，不能据此断定它毫无价值。"
            ),
            "",
            "| 查法 | 两题均能核实的对数 | 补查次数 | 无新增行的补查 |",
            "|---|---:|---:|---:|",
        ]
    )
    for arm in POLICIES:
        r = result["summary"][arm]
        lines.append(f"| {ARM[arm]} | {r['complete_pairs']} | {r['calls'] - n} | {r['no_new_lines']} |")
    lines.extend(
        [
            "",
            "## 逐次核对补查结果",
            "",
            (
                "慢请求按 ≥180 毫秒计算，含失败下单。每次给出到当前调用为止的累计去重结果。"
                "查询起止相对监控起点，以容器时钟筛选，显示数的分母是工具筛选后、截断前的行数。"
            ),
            "",
            (
                "在已取得的页面中枚举保留哪些页仍能得出相同判断。"
                "始终保留摘要，后续页面的内容也固定。这个试验不模拟删去一次查询后模型会改选什么工具。"
                "查询函数来自锁定的 HolmesGPT 版本，未运行大模型或集群。"
            ),
            "",
        ]
    )
    for name, item in result["records"].items():
        lines.extend(_case(name, item))
    return "\n".join(lines)
