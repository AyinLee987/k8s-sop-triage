"""Review the two sides of each target-port comparison in the fixed FL learning cohort."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import grading_feedback, holmes_io, service_preview, service_requirements

_LABELS = {
    "matched": "目标端口匹配",
    "service": "缺 Service 映射",
    "slice": "缺切片端口",
    "both": "两侧都缺",
    "review_partial": "部分就绪成员的切片端口无法核实",
    "conflict": "就绪切片的端口核对结果相互冲突",
    "review_members": "核对成员地址和就绪状态",
    "review_difference": "核对切片与清单差异",
    "review_mapping": "核对 Service 映射差异或冲突",
}


def collect(run=None, *, review_fields=False):
    expected = (run + ".json",) if run is not None else trajectory_cost.FILES
    if not expected or not set(expected) <= set(trajectory_cost.FILES):
        raise ValueError("invalid learning cohort")
    root = trajectory_cost.DEFAULT
    paths = trajectory_cost.sources(root / expected[0] if run is not None else root)
    if tuple(p.name for p in paths) != expected:
        raise ValueError("incomplete cohort")
    runs = {}
    for path in paths:
        raw = holmes_io.read_response(path)
        if grading_feedback.FIELDS.intersection(raw):
            raise ValueError("unexpected feedback")
        data = service_requirements.inspect(raw, review_fields=review_fields)
        if data["state"] != "ready":
            raise ValueError("unverified investigation")
        runs[path.stem] = data
    summary = service_requirements.cohort(runs)
    if review_fields:
        summary["impact"] = service_requirements.impact(runs)
    return {"version": 2 if review_fields else 1, "summary": summary, "runs": runs}


def _labels(needs):
    return " · ".join(f"{_LABELS[key]} {count}" for key, count in sorted(needs.items()))


def render(result):
    s = result["summary"]
    lines = [
        f"{s['runs']} 份调查，{s['pages'].get('checked', 0)} 页可分组，共 {s['groups']} 个页内服务组。",
        "切片首次可见时 · " + (_labels(s["initial"]) or "没有可核对的组"),
        f"随后有可核验的同名 Service 回包的组数为 {s['later_groups']}，补查类别曾改变的组数为 {s['changed_groups']}。",
    ]
    if "impact" in s:
        impact = s["impact"]
        lines.append(
            f"同轮与默认规则对照，{impact['groups']} 组新增观测，{impact['selector']} 组选择器判定改变，"
            f"{impact['mapping']} 组端口映射判定改变，{impact['need']} 组补查类别改变。"
        )
    for name, review in result["runs"].items():
        for page in review["pages"]:
            if not page["items"]:
                continue
            needs = Counter(item["first"]["need"] for item in page["items"])
            lines.append(f"\n{name} #{page['call']} · 第 {page['visible_from']} 轮 · {_labels(needs)}")
            if "port_service" in page:
                lines.append(f"仅为 {page['port_service']} 请求切片端口，其他服务只核对成员。")
            elif not page["slice_ports"]:
                lines.append(
                    "端口只在成员层级读取。请核对所属切片的端口。"
                    if page["nested_ports"]
                    else "未读取切片端口。"
                )
            elif page["missing_fields"]:
                lines.append("切片端口未读取的字段包括 " + "、".join(page["missing_fields"]) + "。")
            for item in page["items"]:
                first = item["first"]
                if first["selector"] in ("different", "conflict"):
                    lines.append(f"{item['service']} 的选择器需要单独核查。")
                for step in item["later"]:
                    warning = " · 选择器需要单独核查" if step["selector"] in ("different", "conflict") else ""
                    lines.append(
                        f"{item['service']} 第 {step['visible_from']} 轮再核对 · {_LABELS[step['need']]}{warning}"
                    )
    lines.extend(["", "清单只提供比较目标。后到的配置单列，不能倒填先前判断。端口匹配也无法证明实际流量到达。"])
    return "\n".join(lines)


def preview_text(run, item):
    lines = [
        f"{run} #{item['call']} · {item['service']} · 截至第 {item['through']} 轮 · {_LABELS[item['need']]}",
        "仅核对所选服务。未发送请求，也未替换原来的查询。",
    ]
    if item["basis"]:
        lines.append("已核对的 Service 回包 " + "、".join(f"#{n}" for n in item["basis"]))
    if "original" in item:
        calls = "、".join(f"#{s['call']}" for s in item["supplemental"])
        lines.append(
            f"其中 {calls} 来自补充字段核对。同一轮按默认规则判断为{_LABELS[item['original']['need']]}。"
        )
    if item["selector"] in ("different", "conflict"):
        lines.append("选择器另有差异或冲突，请核查实际选中的应用。")
    if not item["drafts"]:
        lines.append("不生成字段补查草稿。")
    for draft in item["drafts"]:
        lines.append(json.dumps(draft, ensure_ascii=False, indent=2))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--review-fields", action="store_true", help="compare supplemental Service fields")
    parser.add_argument("--run", choices=[Path(p).stem for p in trajectory_cost.FILES])
    parser.add_argument("--json", action="store_true", help="include checkpoints for each Service on each page")
    parser.add_argument(
        "--preview", action="store_true", help="preview new read-only requests for one selected Service"
    )
    parser.add_argument("--call", type=int, help="one-based archive number of an EndpointSlice response")
    parser.add_argument("--service", help="exact Service name on the selected page")
    parser.add_argument("--through", type=int, help="use evidence visible through this assistant turn")
    args = parser.parse_args(argv)
    if args.preview:
        if not args.run or args.call is None or not args.service:
            parser.error("--preview requires --run, --call and --service")
    elif any(value is not None for value in (args.call, args.service, args.through)):
        parser.error("--call, --service and --through require --preview")
    try:
        data = collect(args.run, review_fields=args.review_fields)
        if args.preview:
            item = service_preview._select(data["runs"][args.run], args.call, args.service, args.through)
            print(
                json.dumps({"run": args.run, **item}, sort_keys=True)
                if args.json
                else preview_text(args.run, item)
            )
            return
        print(json.dumps(data, sort_keys=True, allow_nan=False) if args.json else render(data))
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        OSError,
        RecursionError,
        OverflowError,
    ):
        if args.preview:
            parser.exit(2, "Cannot verify that Service on the selected page and turn.\n")
        parser.exit(2, "Cannot verify all selected original records.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
