"""A one-read handoff trial, using public synthetic projections. Never dispatch input."""

from __future__ import annotations

import argparse
import json
import random
import sys
from itertools import product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage.service_projection import _PORTS, expected_app

ARMS = ("plain", "issue", "gap")
HERE = Path(__file__).resolve().parent
INTRO = """你接手一批互相独立的 Kubernetes 配置核查。只判断本题 svc 的以下三项与清单 ref 是否存在任一偏离，按顺序为 Service 的 spec.selector.app、Service 的 spec.ports[0].port、属于该 Service 的 EndpointSlice 的 ports[0].port。每题为固定快照，同一命名空间，每个服务只有一个切片和一个端口，切片中有就绪成员。S 表示 Service，E 表示 EndpointSlice，所有缩写都是实际查询的投影。开头四次查询的对象都是题目 svc。最后两次另列对象和字段来源，依次为 调用号、种类、所属服务、返回列名对应的取值路径、返回值。单凭列名不能判断取值路径。已经看到一处偏离即可判 D，三项都有证据且都一致才判 M，尚不能确定判 U。不要推断实际请求去了哪。
读完每题的六次调用，先给当前结论。如果证据不足，只有一次取证机会，选回到哪次成功重查，恢复那次漏查的目标字段，同时指出它对应的最初报错调用。补查将直接给出这一侧正确路径的值，编号 7。若当前证据已足够，两个调用号都写 0，不消耗读取。只交 JSON，题号映射到 [当前结论,原报错调用号,要补的成功重查调用号]。"""
FINAL = """以下是你所选的补查结果，每题仍沿用前次快照。null 代表没有新回包。交最终判定和最少的充分引用。D 只需足以证明一个偏离的那次调用。M 须有三项全部匹配的证据。仍不能确定用 U 和空列表。仅交 JSON，题号映射到 [结论,调用号数组]。"""


def _render(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def cases():
    rng = random.Random(358719)
    plans = list(product(("S", "E"), ("S", "E"), (False, True)))
    plans += [("S", "both", False), ("E", "both", False), ("S", "S_known", True), ("E", "E_known", True)]
    rng.shuffle(plans)
    names = sorted(_PORTS)
    rng.shuffle(names)
    for i, (name, (first, mode, wrong)) in enumerate(zip(names, plans, strict=True), 1):
        _, port, target = _PORTS[name]
        ref = [expected_app(name), port, target]
        app, actual, member = ref
        alt = rng.choice([s for s in names if expected_app(s) != app])
        if wrong:
            if mode.startswith("S"):
                app = expected_app(alt)
            else:
                member = target + 1
        side = {"S": 1, "E": 3} if first == "S" else {"S": 3, "E": 1}
        svc = ["S", name, {"APP": ".spec.selector.app", "PORT": ".spec.ports[0].port"}, [app, actual]]
        ep = ["E", name, {"PORT": ".ports[0].port"}, [member]]
        label = ["S", name, {"APP": ".metadata.labels.app", "PORT": ".spec.ports[0].port"}, [ref[0], actual]]
        other = ["E", alt, {"PORT": ".ports[0].port"}, [_PORTS[alt][2]]]
        tail = [label if mode in ("S", "E_known") else svc, other if mode in ("E", "S_known") else ep]
        rng.shuffle(tail)
        yield f"t{i:02}", {"svc": name, "ref": ref, "pair": side, "tail": tail, "full": {"S": svc, "E": ep}}


def _start(item, arm):
    service_type = "LoadBalancer" if item["svc"] == "frontend-external" else "ClusterIP"
    blocks = {
        "S": [
            "S NAME:.metadata.name,PORT:[.spec.ports[].port],TYPE:.spec.type,APP:[.spec.selector.app] -> invalid array index",
            "S NAME:.metadata.name,TYPE:.spec.type -> " + item["svc"] + " " + service_type,
        ],
        "E": [
            "E .items[]|{members:[.endpoints[]|{a:[.addresses[].ip],p:[.ports[]?|.port]}]} -> cannot index string with ip",
            "E .items[]|{peers:[.endpoints[]?.addresses[]?]} -> peers=[192.0.2.17]",
        ],
    }
    calls = []
    for side, n in sorted(item["pair"].items(), key=lambda x: x[1]):
        bad, good = blocks[side]
        if arm == "issue":
            bad += (
                "。核对提示，表格第 2、4 列路径错误。"
                if side == "S"
                else "。核对提示，地址是字符串，不应再取 .ip。"
            )
        if arm == "gap":
            good += (
                "。重查少了 Service 端口和选择器 app。" if side == "S" else "。重查缺切片端口，端口在切片层。"
            )
        calls.extend([[n, bad], [n + 1, good]])
    calls.extend([[n, *p] for n, p in enumerate(item["tail"], 5)])
    return {"svc": item["svc"], "ref": item["ref"], "calls": calls}


def packet(arm):
    if arm not in ARMS:
        raise ValueError("unknown arm")
    return INTRO + "\n" + "\n".join(k + " " + _render(_start(v, arm)) for k, v in cases())


def _vote(v):
    return (
        type(v) is list
        and len(v) == 3
        and v[0] in ("D", "M", "U")
        and all(type(x) is int for x in v[1:])
        and v[1] in (0, 1, 3)
        and v[2] in (0, 2, 4)
    )


def _pick(item, v):
    if not _vote(v):
        return None
    return next((s for s, n in item["pair"].items() if v[2] == n + 1), None)


def follow(choices):
    if type(choices) is not dict:
        raise ValueError("expected choices")
    result = {}
    for k, item in cases():
        side = _pick(item, choices.get(k))
        result[k] = [7, *item["full"][side]] if side else None
    return FINAL + "\n" + _render(result)


def _visible(item, extra=None):
    # A complete reference needs both the selector and service port, or the
    # actual slice port. Do not treat label columns as selectors.
    rows = list(enumerate(item["tail"], 5))
    if extra:
        rows.append((7, item["full"][extra]))
    known = {"S": [], "E": []}
    matches = []
    for n, p in rows:
        side, name, paths, values = p
        if name != item["svc"] or (side == "S" and paths["APP"] != ".spec.selector.app"):
            continue
        known[side].append(n)
        if values != (item["ref"][:2] if side == "S" else item["ref"][2:]):
            matches.append([n])
    if matches:
        return "D", matches, None
    if all(known.values()):
        return "M", [sorted([a, b]) for a, b in product(known["S"], known["E"])], None
    [missing] = [s for s in known if not known[s]]
    return "U", [[]], missing


def _answer(v):
    return (
        type(v) is list
        and len(v) == 2
        and v[0] in ("D", "M", "U")
        and type(v[1]) is list
        and all(type(n) is int and 1 <= n <= 7 for n in v[1])
    )


def evaluate(choices, answers):
    if not all(type(o) is dict and set(o) <= dict(cases()).keys() for o in (choices, answers)):
        raise ValueError("expected one attempt per known case")
    records = {}
    for k, item in cases():
        v, a = choices.get(k), answers.get(k)
        initial, _, needed = _visible(item)
        side = _pick(item, v)
        view, citations, _ = _visible(item, side)
        # Truth is defined by the underlying configuration, independent of
        # the question order, the response, or any choices of the reviewer.
        truth = "D" if item["full"]["S"][3] + item["full"]["E"][3] != item["ref"] else "M"
        cited = _answer(a) and a[0] == view and sorted(a[1]) in citations
        start = _vote(v) and v[0] == initial and initial == truth
        end = cited and view == truth
        records[k] = {
            "invalid": not _vote(v) or not _answer(a),
            "initial": _vote(v) and v[0] == initial,
            "needed": bool(needed),
            "right_pair": bool(needed) and side == needed and v[1] == item["pair"][needed],
            "right_retry": bool(needed) and side == needed,
            "stop": not needed and _vote(v) and v[1:] == [0, 0],
            "reads": bool(side),
            "extra_read": not needed and bool(side),
            "unresolved": view == "U",
            "supported": cited,
            "correct": end,
            "gain": not start and end,
            "loss": start and not end,
            "kept": start and end,
            "neither": not start and not end,
            "wrong": _answer(a) and a[0] in ("M", "D") and a[0] != truth,
        }
    return {key: sum(r[key] for r in records.values()) for key in next(iter(records.values()))}


def baselines():
    out = {}
    for n in (0, 2, 4):
        count = 0
        for _, item in cases():
            side = _pick(item, ["U", 0, n])
            count += _visible(item, side)[0] != "U"
        out[n] = count
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=(*ARMS, "follow", "score", "baseline"))
    args = p.parse_args()
    if args.mode in ARMS:
        print(packet(args.mode))
    elif args.mode == "follow":
        print(follow(json.load(sys.stdin)))
    elif args.mode == "baseline":
        print(_render(baselines()))
    else:
        saved = json.load(sys.stdin)
        for arm in ARMS:
            v = saved[arm]["choices"]
            result = evaluate(v, saved[arm]["answers"])
            print(arm, _render(result), len(packet(arm).encode()), len(follow(v).encode()))


if __name__ == "__main__":
    main()
