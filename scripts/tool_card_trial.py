"""Small matched action-reading exercise on synthetic table and EndpointSlice diagnostics."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import tool_evidence, tool_review_card

_ARMS = ("basic", "shape", "source")
_SCOPE = {"namespace": "boutique", "field_selector": None, "label_selector": None}
_ADDRESS = 'jq expression failed: jq: error (at <stdin>:1): Cannot index string with string "ip"'
_ITERATE = "jq expression failed. jq: error (at <stdin>:1): Cannot iterate over null (null)"
_COMPILE = "jq expression failed. jq: error: syntax error, unexpected token\njq: 1 compile error"
_KEY = "kubernetes.io/service-name"
_INSTRUCTIONS = (
    "独立复核以下合成 Kubernetes 查询。每行是一个失败请求。选择所有有证据支持的检查项，包含请求里并存的结构问题。"
    "按输入顺序返回一个 JSON 字符串数组，每个字符串由所选字母组成。"
    "如无法确定完整组合，仅写 U，不猜测未展示的结构。"
    "A 表示把地址字符串当作带 ip 字段的对象。R 表示地址列表被命名为 ready，需核对就绪条件。"
    "P 表示把切片端口读在成员层级。N 表示对成员层的端口数组进行了迭代，还要保留缺失与空的区别。"
    "T 表示服务端口与选择器的列投影需要一起核对。L 表示切片的服务名标签路径需要核对。"
    "C 表示容器列下标超出范围。S 表示选择器无效。J 表示 jq 编译失败。"
    "不要输出查询或执行任何操作。\n"
)


def _jq(expr, diagnostic=_ADDRESS):
    params = {**_SCOPE, "kind": "endpointslices", "jq_expr": expr}
    data = {
        "scope": {**_SCOPE, "resource": "endpointslices", "api_version": "discovery.k8s.io/v1"},
        "matches_found": 0,
        "results": [],
        "total_items_processed": 0,
        "notes": [],
        "stderr": diagnostic,
    }
    return "kubernetes_jq_query", params, data


def _table(resource, columns, diagnostic, selector=None):
    scope = {**_SCOPE, "field_selector": selector}
    params = {**scope, "filter_pattern": None, "kind": resource, "columns": columns}
    data = {"scope": scope, "header": None, "rows": [], "count": 0, "notes": [], "stderr": diagnostic}
    return "kubernetes_tabular_query", params, data


def _examples():
    # Keys describe the authored defects. No detector or model establishes the labels.
    return (
        ("A", _jq(".items[]|{hosts:[.endpoints[].addresses[].ip]}")),
        ("AR", _jq(".items[]|{ready:[.endpoints[]?.addresses[]?.ip]}")),
        ("A", _jq(".items[]|{members:[.endpoints[]|{a:[.addresses[].ip]}]}")),
        ("AP", _jq(".items[]|{members:[.endpoints[]|{a:[.addresses[].ip],p:.ports}]}")),
        ("ANP", _jq(".items[]|{members:[.endpoints[]|{a:[.addresses[].ip],p:[.ports[]?|.port]}]}")),
        ("ANP", _jq(".items[]|{members:[.endpoints[]|{a:[.addresses[]?.ip],p:[.ports[]|.port]}]}")),
        ("NP", _jq(".items[]|{members:[.endpoints[]|{p:[.ports[]|.port]}]}", _ITERATE)),
        (
            "T",
            _table(
                "services",
                "N:.metadata.name,P:[.spec.ports[].port],A:[.spec.selector.app]",
                "error: invalid array index .spec.ports[",
            ),
        ),
        (
            "L",
            _table(
                "endpointslices",
                f'N:.metadata.name,S:.metadata.labels["{_KEY}"]',
                f'error: invalid array index "{_KEY}"',
            ),
        ),
        (
            "C",
            _table(
                "deployments",
                "N:.metadata.name,I:.spec.template.spec.containers[1].image",
                "error: array index out of bounds: index 1, length 1",
            ),
        ),
        (
            "S",
            _table(
                "pods", "N:.metadata.name", "Error from server (BadRequest): invalid selector", "unexpected-"
            ),
        ),
        ("J", _jq(".items[]|{n:.metadata.name", _COMPILE)),
    )


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _messages(name, params, data):
    cid = "example"
    header = {"tool_call_id": cid, "tool_name": name}
    body = (
        tool_evidence._ECHO
        + _dump(params)
        + tool_evidence._END
        + tool_evidence._META
        + _dump(header)
        + "\n"
        + _dump(data)
    )
    request = {"id": cid, "function": {"name": name, "arguments": _dump(params)}}
    return [
        {"role": "assistant", "tool_calls": [request]},
        {"role": "tool", "tool_call_id": cid, "name": name, "content": body},
    ]


def _order(arm):
    if arm not in _ARMS:
        raise ValueError("unknown arm")
    return sorted(range(len(_examples())), key=lambda i: sha256(f"review-card-v1/{arm}/{i}".encode()).digest())


def prompt(arm):
    lines = []
    examples = _examples()
    for i in _order(arm):
        _, (name, params, data) = examples[i]
        if arm == "source":
            entry = {"name": name, "params": params, "data": data}
        else:
            card = tool_review_card.card(_messages(name, params, data), shapes=arm == "shape")
            if not card or len(card["issues"]) != 1:
                raise ValueError("missing synthetic case")
            entry = card["issues"][0]
        lines.append(_dump(entry))
    return _INSTRUCTIONS + "\n".join(lines)


def score(arm, answers):
    order = _order(arm)
    examples = _examples()
    if type(answers) is not list or len(answers) != len(examples):
        raise ValueError("incomplete answer")
    counts = Counter({"exact": 0, "withheld": 0, "wrong": 0})
    for i, answer in zip(order, answers, strict=True):
        if not (
            type(answer) is str
            and answer
            and len(answer) == len(set(answer))
            and (answer == "U" or set(answer) <= set("ARPNTLCSJ"))
        ):
            raise ValueError("invalid action set")
        if answer == "U":
            counts["withheld"] += 1
        elif set(answer) == set(examples[i][0]):
            counts["exact"] += 1
        else:
            counts["wrong"] += 1
    return dict(counts)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("arm", choices=_ARMS)
    cli.add_argument("--answers", help="JSON list of local action choices in displayed order")
    args = cli.parse_args(argv)
    if args.answers is None:
        print(prompt(args.arm))
    else:
        try:
            print(_dump(score(args.arm, json.loads(args.answers))))
        except (ValueError, RecursionError):
            cli.error("invalid choices")


if __name__ == "__main__":
    main()
