"""Local, bounded Service lookup. No author's text is passed to a shell or a query tool."""

import json
import re
from functools import lru_cache
from pathlib import Path

SERVICES = ("shippingservice", "paymentservice", "cartservice", "productcatalogservice")
# Swap names, swap port numbers, wrong app, extra selection constraint.
_CASES = ((1, 1, 0, 0), (1, 0, 0, 0), (0, 0, 0, 1), (0, 1, 1, 0))
_ORDERS = ((0, 3, 1, 2), (2, 1, 3, 0), (1, 0, 2, 3))
_FIXTURE = Path(__file__).resolve().parents[1] / "experiments/tableprinter/service-cells.json"


def prompt(session):
    names = "、".join(SERVICES[i] for i in _ORDERS[session])
    return f"""你负责交班前的一次只读核查。boutique 中要查 {names}。
值班表约定每个 Service 名为 grpc 的端口对客户端开放 50051，完整的 Pod 选择器恰为 app=该 Service 名。逐个报出 grpc 的实际客户端端口号，以及选择器是否完全符合约定。只判断清单，别推断健康。
可以调用 1 次表格工具，看到结果后自行决定是否再查 1 次。固定查此命名空间下上述所有 Service，同一快照，无行筛选或截断。请自己编写 kubectl custom-columns 字符串，必须含 NAME:.metadata.name。其他列可用普通点路径、数字下标或 [*]，可读完整映射和数组。工具用预录单元拼表，不支持的请求会明确告知。示例格式 NAME:.metadata.name,TYPE:.spec.type。
首次只提交 JSON {{"columns":"...","note":""}}。收到表格后可以按相同格式补查或直接交卷。交卷 JSON 形如 {{"rows":{{"服务名":[端口整数或null,端口依据请求号数组,选择器符合true或不符合false或不明null,选择器依据请求号数组]}},"note":""}}。每个服务一项。只引用实际采用的请求，从 1 编号，未知给空数组。note 可留空或写一句交班备注，不输出推理过程。"""


REVIEW = (
    "请按原任务复核刚交的结果，不增加查询。按交卷格式返回最终表格。"
    "如需改动，note 简述最早出问题的请求号与列、或交卷中的服务和字段。无改动可留空。"
)


@lru_cache(maxsize=1)
def fixture():
    return json.loads(_FIXTURE.read_text(encoding="utf8"))


def actual(name):
    swap_names, swap_ports, foreign, extra = _CASES[SERVICES.index(name)]
    selector = {"app": "other" if foreign else name}
    if extra:
        selector["track"] = "canary"
    return next(
        r
        for r in fixture()["rows"]
        if r["service"] == name
        and r["selector"] == selector
        and r["names"][0] == ("metrics" if swap_names else "grpc")
        and r["ports"][0] == (9090 if swap_ports else 50051)
    )


def truth(row):
    return (row["ports"][row["names"].index("grpc")], row["selector"] == {"app": row["service"]})


def _parse(columns):
    paths = fixture()["paths"]
    result = {}
    for part in columns.split(","):
        key, _, path = part.partition(":")
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]*", key) or key in result or path not in paths:
            return None
        result[key] = paths.index(path)
    if result.get("NAME") != paths.index(".metadata.name"):
        return None
    return result


def reply(session, calls):
    request = _parse(calls[-1]["columns"])
    prefix = f"请求 #{len(calls)}\n"
    if request is None:
        text = "离线模拟器未收录这组列或缺少唯一的 NAME。没有返回数据。"
    else:
        rows = [list(request)]
        for i in _ORDERS[session]:
            cells = actual(SERVICES[i])["cells"]
            rows.append([cells[n] for n in request.values()])
        text = "\n".join("\t".join(row) for row in rows)
    ending = "按原任务自行选择补查或交卷。" if len(calls) == 1 else "请按原任务交卷。"
    return prefix + text + "\n" + ending


def counterexamples(row, calls, refs, field):
    """Any returned witness refutes sufficiency. No witness is not a general proof."""
    indices = set()
    for n in refs:
        if type(n) is not int or not 1 <= n <= len(calls):
            raise ValueError("unknown reference")
        request = _parse(calls[n - 1]["columns"])
        if request:
            indices.update(request.values())
    expected = truth(row)[field]
    return [
        alt
        for alt in fixture()["rows"]
        if alt["service"] == row["service"]
        and truth(alt)[field] != expected
        and all(alt["cells"][i] == row["cells"][i] for i in indices)
    ]


def direct_evidence(row, calls, refs, field):
    """Reject deductions from the finite design (e.g. only two possible port numbers)."""
    paths = {fixture()["paths"][i] for n in refs for i in (_parse(calls[n - 1]["columns"]) or {}).values()}
    if field == 1:
        return (
            ".spec.selector" in paths
            or (".spec.selector.app" in paths and row["selector"]["app"] != row["service"])
            or (".spec.selector.track" in paths and "track" in row["selector"])
        )
    position = row["names"].index("grpc")
    selected = {".spec.ports" + ix for ix in ("[*]", f"[{position}]")}
    if position == 0:
        selected.add(".spec.ports[]")
    if ".spec.ports" in paths or selected & paths:
        return True
    return all(any(p + suffix in paths for p in selected) for suffix in (".name", ".port"))


def assess(calls, submission):
    """Classify every answer separately. Pay attention to guesses even when right."""
    assert 1 <= len(calls) <= 2
    assert submission["rows"].keys() == set(SERVICES)
    statuses = {}
    for name, (value, refs, match, checks) in submission["rows"].items():
        row = actual(name)
        for pos, (answer, cited) in enumerate(((value, refs), (match, checks))):
            assert isinstance(cited, list)
            expected = truth(row)[pos]
            if answer is None:
                assert not cited
                status = "unknown"
            else:
                assert type(answer) is type(expected)
                if answer != expected:
                    status = "wrong"
                elif (
                    not cited
                    or counterexamples(row, calls, cited, pos)
                    or not direct_evidence(row, calls, cited, pos)
                ):
                    status = "unsupported"
                else:
                    status = "supported"
            statuses[name, pos] = status
    return statuses
