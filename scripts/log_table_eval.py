"""Compare reversible log layouts on a fixed, local FL cohort. Never save log content."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import log_preview, log_table
from triage.holmes_io import history, read_response

TOKENIZER_SHA = "8f9f37ca37fdc4f5fd36d5cf4d3b0e8392edb4e894fd10cc0d70b4957c8633cf"
MODES = ("all", "protected")


def local_ids(path):
    """One pinned vocabulary file. No pretrained code, weights, HTTP calls or tokenizer cache."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size != 6367146:
        raise ValueError("unexpected tokenizer")
    data = path.read_bytes()
    if sha256(data).hexdigest() != TOKENIZER_SHA:
        raise ValueError("tokenizer hash mismatch")
    import tokenizers

    if tokenizers.__version__ != "0.22.2":
        raise ValueError("expected tokenizers 0.22.2")
    codec = tokenizers.Tokenizer.from_str(data.decode("utf8"))
    codec.no_truncation()
    codec.no_padding()
    return lambda text: codec.encode(text, add_special_tokens=False).ids


def local_tokenizer(path):
    encode = local_ids(path)
    return lambda text: len(encode(text))


def _count(text):
    """Only a byte comparison when no reference tokenizer is supplied."""
    return len(text.encode())


def compare(message, returned, uses, count, protect):
    before = count(message)
    stats = Counter(calls=1, before=before, carried=before * uses, original_bytes=_count(message))
    if not returned:
        return stats
    if not message.endswith(returned):
        raise ValueError("tool body is not a complete suffix")
    prefix = message[: -len(returned)]
    body, footer = log_preview.split_output(returned)
    page = log_table.pack(body, protect=protect)
    if prefix + page.restore() + footer != message:
        raise ValueError("original message cannot be restored")
    stats["verified"] = 1
    lines = body.split("\n")
    slow = 0
    paired = log_preview.failed_pairs(lines)
    paired_lines = 0
    signals = 0
    important = []
    for index, line in enumerate(lines):
        row = log_preview.parse(line)
        is_slow = row.get("message") == "request complete" and log_preview.latency(row) >= 180
        is_signal = bool(log_preview.log_signals(line))
        req = row.get("http.req.id")
        is_pair = (
            isinstance(req, str)
            and req in paired
            and row.get("message") in ("request complete", "request error")
        )
        slow += is_slow
        signals += is_signal
        paired_lines += is_pair
        if is_slow or is_signal or is_pair:
            important.append(index)
    stats.update(slow=slow, signals=signals, pairs=len(paired), paired_lines=paired_lines)
    if not page.grouped:
        return stats
    candidate = prefix + page.text + footer
    saved = before - count(candidate)
    if saved <= 0:
        stats.update(reverted=1, avoided_growth=-saved)
        return stats
    rendered = page.text.split("\n")[2:]
    if len(rendered) != len(lines):
        raise ValueError("line count changed")
    changed = sum(rendered[i] != "|" + lines[i] for i in important)
    if protect and changed:
        raise ValueError("protected observation lost its field labels")
    stats.update(
        packed=1,
        grouped_lines=page.grouped,
        important_grouped=changed,
        removed=saved,
        carried_removed=saved * uses,
        bytes_removed=_count(message) - _count(candidate),
    )
    return stats


def measure(data, calls, count, *, modes=MODES):
    """Use the exact same in-memory messages for layout and cost analysis."""
    messages = {m["tool_call_id"]: m["content"] for m in history(data) if m["role"] == "tool"}
    run = {mode: Counter() for mode in modes}
    for row in calls:
        if row["tool"] != "fetch_pod_logs":
            continue
        call = data["tool_calls"][row["call"] - 1]
        msg = messages[call["tool_call_id"]]
        returned = call["result"]["data"] if row["matched"] else None
        for mode in modes:
            run[mode].update(compare(msg, returned, row["uses"], count, mode == "protected"))
    return run


def evaluate(src, count=None):
    results = {}
    totals = {mode: Counter() for mode in MODES}
    for path in trajectory_cost.sources(src):
        data = read_response(path)
        _, calls = trajectory_cost.audit(data)
        run = measure(data, calls, count or _count)
        for mode in MODES:
            totals[mode].update(run[mode])
        results[path.stem] = run
    return {"unit": "reference_tokens" if count else "bytes", "totals": totals, "runs": results}


def report(data):
    unit = "参考 token" if data["unit"] == "reference_tokens" else "UTF-8 字节"
    whole = Counter(data["totals"]["all"])
    lines = [
        "# 日志表头合并实验",
        "",
        f"{len(data['runs'])} 份轨迹，共 {whole['calls']} 次日志调用。可核对完整正文的 {whole['verified']} 次均已逐字节还原，其余保持原样。",
        f"全部日志消息首次合计 {whole['before']:,} {unit}，按原轨迹后续请求数重复计入后合计 {whole['carried']:,} {unit}。包括工具头部与查询说明。",
        "",
        "| 处理方式 | 缩短的消息 | 计量后撤回 | 首次合计减少 | 随历史累计减少 | 省去字节 | 重点行改为数组 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]

    def saving(row, field, base):
        n = row[field]
        return f"{n:,}（{n / row[base]:.2%}）" if row[base] else "无样本"

    for mode in MODES:
        row = Counter(data["totals"][mode])
        title = "全部可转换行" if mode == "all" else "保留重点行的字段名"
        lines.append(
            f"| {title} | {row['packed']} | {row['reverted']} | {saving(row, 'removed', 'before')} | {saving(row, 'carried_removed', 'carried')} | {row['bytes_removed']:,} | {row['important_grouped']} |"
        )
    lines += [
        "",
        f"重点行覆盖 {whole['slow']} 条慢请求完成日志、{whole['signals']} 条固定信号和 {whole['pairs']} 对错误与 5xx 完成记录。类别可能重叠，按返回页计数。",
        "两种方案都保留全部行、顺序和字段值。重点行转成数组仍能还原，但读者必须查表头才能确认字段含义。",
        "",
    ]
    if data["unit"] == "reference_tokens":
        lines += [
            "参考分词器为固定版本 DeepSeek-V4-Flash，每条可见工具消息单独编码，不添加特殊 token。只有消息字节数和参考 token 都减少时才采用表头格式。",
            "没有模拟消息模板、缓存命中、输出变化或补查。实际模型版本和实际费用不能从这些数字确定。",
        ]
    else:
        lines += ["未使用分词器，按字节选取较短的记录。字节数减少并不保证 token 数减少。"]
    lines += ["详见同目录的 summary.json。仅做本地回放，未修改原始日志、真实工具或评分。", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=trajectory_cost.DEFAULT)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, help="optional pinned tokenizer.json for local counting")
    args = parser.parse_args()
    if args.out.exists() or args.out.is_symlink():
        parser.error("output must be a new directory")
    counter = local_tokenizer(args.tokenizer) if args.tokenizer else None
    summary = evaluate(args.source, counter)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf8")
    (args.out / "report.md").write_text(report(summary), encoding="utf8")
    print(json.dumps(summary["totals"]))


if __name__ == "__main__":
    main()
