"""Produce balanced, blinded sheets from synthetic query replies only."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

import service_receipt_replay as receipts

from triage import decision_correction, service_recovery, tool_coach, turn_replay

cases = receipts.cases
lab = receipts.lab
_require = lab._require
_NAMES = ("frontend-external", "cartservice", "redis-cart")
_ARMS = ("original", "corrected", "summary")
_BOOKS = ("A", "B", "C")
_MODES = {
    "aligned": "M",
    "slice_port": "D",
    "ready_match": "M",
    "ready_other": "D",
    "unknown_ready": "R",
    "mixed": "X",
    "gap_match": "P",
    "gap_other": "P",
    "selector": "S",
    "service_target": "T",
    "error_alone": "U",
    "empty": "U",
}
_RULES = """以下均为独立的模拟调查。仅依据每行给出的部署清单和调用结果判断。ref 数组依次为应用标签、端口名、协议、公开端口、目标端口。svc 和 slices 是对指定服务的读取。编号为本题调用号，顺序可能打乱。端口判断只针对本页有地址且 ready 明确为 true 的成员，切片的端口适用于该切片内所有成员。用 Service 的 targetPort、端口名和协议比较。调用失败、空页、缺失的核对信息都不能补全事实。若提供 ready_ports，它仅计上述就绪成员，members 是总数，matched、different、unresolved 分别表示其所属切片的完整端口匹配、完整端口不匹配、端口无法核实。null 表示未提供可用计数。

每行按以下优先顺序选第一条有证据的结论。
S 选择器 app 与清单不同。
T Service 目标端口与清单不同。
X 明确就绪的成员中，既有匹配又有不匹配。
P 有明确就绪的成员端口无法核实，同时至少有一条完整可比的记录。
M 至少有一个符合条件的成员，且其余符合条件的成员也全部匹配。
D 至少有一个符合条件的成员，且其余符合条件的成员也全部不匹配。
R 有切片明细或有效计数，可以看出没有明确就绪且带地址的成员。
U 现有证据不能判断以上情况。

只交一个 JSON 对象，键为每行 id，值为 [结论字母,依据的调用号数组]。S、T 只引用 Service。X、P、M、D、R 引用 Service 和支持判断的切片调用号，按升序。U 用空数组。不把报错本身当作配置证据。"""


def _fixture(name, mode, flip):
    if mode in ("error_alone", "empty"):
        return lab._fixture(name, "aligned")
    if mode in ("selector", "service_target", "unknown_ready"):
        return lab._fixture(name, mode)
    variant = {
        "aligned": "both_match",
        "slice_port": "both_differ",
        "ready_match": "not_ready",
        "ready_other": "not_ready",
        "gap_match": "name",
        "gap_other": "protocol",
        "mixed": "mixed",
    }[mode]
    first = "slice_port" if mode in ("slice_port", "ready_other", "gap_other") else "aligned"
    return cases._fixture(name, variant, first, flip)


def _order():
    # Balance each fault across readers and each reader across services and arms.
    shifts = list(range(len(_MODES)))
    random.Random(32174).shuffle(shifts)
    for i, mode in enumerate(_MODES):
        for j, name in enumerate(_NAMES):
            yield i, j, mode, name, (j + shifts[i]) % 3


def _visible(history):
    bodies = {}
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        fn = req["function"]
        params = json.loads(fn["arguments"])
        status, text = turn_replay.visible_body(params, reply, fn["name"])
        _require(status == "verified")
        body = json.loads(text)
        bodies[pos["issued"]] = {"error": body["stderr"]} if body["stderr"] else body["results"]
    return bodies


def _page(i, j, mode, name, arm):
    seed = 61800 + i * 101 + j
    rng = random.Random(seed)
    fixture = _fixture(name, mode, rng.choice((True, False)))
    history = cases._history(name, fixture, rng.choice((True, False)))
    if mode in ("error_alone", "empty"):
        receipts._alter(history, mode)
    view = _visible(history)
    _require(view[2] == {"error": lab._DIAGNOSTIC})
    if arm == "original":
        # Both fixed, unedited expressions make the same invalid address access.
        # The first failing reply is the control for that failure, not a service observation.
        if mode not in ("error_alone", "empty"):
            view[3] = dict(view[2])
    elif arm == "summary":
        adopted = {"turn": 2, "issued": 3, "kind": "address_field", "receipt": "awaiting"}
        state, _ = decision_correction._receipt(history, adopted)
        note = service_recovery._check(history, adopted, state, include_mixed=False)
        view[3] = {"receipt": state, "ready_ports": note.get("ready_ports")}
    else:
        _require(arm == "corrected")
    first = rng.randint(2, 71)
    service, error = rng.sample([first, first + 1], 2)
    retry = first + 2
    rows = [{"n": service, "svc": view[1]}, {"n": error, "slices": view[2]}, {"n": retry, "slices": view[3]}]
    rng.shuffle(rows)
    title, port, target = lab.control._PORTS[name]
    page = {
        "ref": ["frontend" if name == "frontend-external" else name, title, "TCP", port, target],
        "calls": rows,
    }
    actual = _MODES[mode]
    visible = actual
    if (arm == "original" and actual not in ("S", "T")) or (arm == "summary" and actual == "X"):
        visible = "U"
    basis = [service] if visible in ("S", "T") else [] if visible == "U" else [service, retry]
    return page, {"case": 3 * i + j, "arm": arm, "full": actual, "key": [visible, basis]}


def _dump(row):
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def build():
    sheets, keys = {}, {}
    for n, book in enumerate(_BOOKS):
        ordered = list(_order())
        random.Random(9017 + n).shuffle(ordered)
        lines = [_RULES, ""]
        keys[book] = {}
        for number, (i, j, mode, name, slot) in enumerate(ordered, 1):
            arm = _ARMS[(slot + n) % 3]
            page, key = _page(i, j, mode, name, arm)
            code = book + str(number).zfill(2)
            keys[book][code] = key
            lines.append(_dump({"id": code, **page}))
        sheets[book] = "\n".join(lines) + "\n"
        _require(Counter(k["arm"] for k in keys[book].values()) == dict.fromkeys(_ARMS, 12))
    return sheets, keys


def manifest(sheets, keys):
    return {
        "version": 1,
        "books": {k: sha256(s.encode()).hexdigest() for k, s in sheets.items()},
        "reference_sha256": sha256(_dump(keys).encode()).hexdigest(),
        "scenarios": len(_NAMES) * len(_MODES),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    sheets, keys = build()
    if args.out is not None:
        args.out.mkdir(exist_ok=False)
        for k, s in sheets.items():
            with (args.out / (k + ".txt")).open("x", encoding="utf8", newline="\n") as f:
                f.write(s)
    print(json.dumps(manifest(sheets, keys), sort_keys=True))


if __name__ == "__main__":
    main()
