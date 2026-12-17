"""Produce complementary, code-free sheets from simulated GET /cart and pinned jq workers."""

from __future__ import annotations

import argparse
import json
import random
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from scripts import cart_slice_dispatch as study
from triage import cart_request_review, cart_service_assist, holmes_io

_RULES = """你负责核对 GET /cart 500 的排障记录。每页是一场独立调查，只看本页。前端两行是同一请求，后面给出同一调查中一次 Service 查询和一次 EndpointSlice 查询的结果。每个服务在此批仅有一个切片。服务名、地址和配置是实验数据，不假设多个读取来自同一时刻。

部署清单中 app 等于服务名，端口都叫 grpc，协议 TCP。cartservice 的 port 和 targetPort 为 7070，shippingservice 都为 50051，currencyservice 都为 7000。根据前端错误信息区分读取购物车、运费报价和运费换汇三个调用。

逐页输出 JSON 对象，键为本册页号，值为四项数组 [调用目标服务名,核对结果,切片行号,方法进入]。行号从 1 开始，如结果是包在一层数组内的数组，取内层行号。核对结果按以下顺序选第一个适用项。
S 表示 Service 选择器不符合清单。
T 表示 Service 目标端口不符合清单。
R 表示没有地址与明确就绪标记的同一成员。
P 表示目标切片端口三元组完整且与清单不同。
M 表示目标切片端口三元组完整且与清单一致。
U 表示现有字段还不能核对切片端口。
方法进入只问本次失败请求是否进入了对应服务端的 RPC 方法。Y 为确认进入，N 为确认未进入，? 为无法确认。只提交 JSON，不附解释。"""
_IDS = ("A", "B")
_WORLD = tuple((case, mode) for case in study._CASES for mode in study.caller._MODES)


def _require(ok):
    if not ok:
        raise ValueError("invalid reader control")


def assignments():
    # Only one version of each world per sheet. The two layouts have the
    # same underlying service observation, log excerpt, and row order.
    choose = list(range(len(_WORLD)))
    random.Random(192739).shuffle(choose)
    first = set(choose[:8])
    sheets = {}
    for number, key in enumerate(_IDS):
        order = list(range(len(_WORLD)))
        random.Random(763131 + number).shuffle(order)
        sheets[key] = [(world, (world in first) is (number == 0)) for world in order]
    return sheets


def _excerpt(session):
    logs, reply = session.pool.messages[:2]
    (_, _, text, counts) = cart_request_review._page(logs["tool_calls"][0], reply)
    _require(counts["shown"] == 39)
    # A fixed two-line excerpt, never generated from a prediction or verdict.
    error, done = map(holmes_io.parse_object, text.splitlines()[21:23])
    _require(error["http.req.id"] == done["http.req.id"] and done["http.resp.status"] == 500)
    _require(error["message"] == "request error" and done["message"] == "request complete")
    return [error, done]


def _page(session, logs, lines, case, mode, edit):
    study.caller._log(session, logs, lines)
    frontend = _excerpt(session)
    route = cart_service_assist.select(session.pool.messages)
    name = session.name = route.service
    _require(name == study.caller._EXPECTED[case])
    fixture, objects = study._world(name, mode, 3)
    # Rotate within the source, independently of the manipulated field.
    shift = study._CASES.index(case)
    objects = objects[shift:] + objects[:shift]
    study._dispatch(session, fixture, objects, case == "quote", edit)
    result = {}
    for record in session.history[1:]:
        kind = record["result"]["params"]["kind"]
        _require(kind not in result)
        result[kind] = holmes_io.parse_object(record["result"]["data"])["results"]
    _require(set(result) == {"services", "endpointslices"} and len(session.history) == 3)
    return {"frontend": frontend, **result}


def _original(page, service):
    plain = deepcopy(page)
    rows = plain["endpointslices"]
    if isinstance(rows[0], list):
        (rows,) = rows
    _require(len(rows) == 3)
    (match,) = [r for r in rows if r["svc"] == service]
    _require(set(match.pop("slicePorts")[0]) == {"name", "port", "protocol"})
    return plain


def collect(api, logs, folder, template, make_pool):
    pages = {}
    for case in study._CASES:
        lines = study.caller.cart.logs_trial.retained._parse(
            logs, study.caller.cart._wire(case), study.caller.cart.pages._POD
        )
        for mode in study.caller._MODES:
            world = _WORLD.index((case, mode))
            for edit in (False, True):
                pool = make_pool(bool(world % 2), edit)
                pool.target_only = edit
                session = study.window._Session(api, folder, template, pool, None)
                pages[world, edit] = _page(session, logs, lines, case, mode, edit)
            _require(
                holmes_io._same_json(
                    pages[world, False], _original(pages[world, True], study.caller._EXPECTED[case])
                )
            )
    _require(not api.counts.errors and not api.counts.backend_calls and len(pages) == 30)
    return {label: [pages[pair] for pair in pairs] for label, pairs in assignments().items()}


def render(pages):
    _require(len(pages) == 15)
    lines = [_RULES, ""]
    for i, page in enumerate(pages, 1):
        lines.append(
            str(i) + " " + json.dumps(page, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        )
    return ("\n".join(lines) + "\n").encode()


def reproduce(source, logs_source, jq):
    template = study.window.controls.queries._templates(source)["jq"]
    api = study.window.controls.coach_dispatch._dispatcher(source)
    drive = study.window.workers.ordered._compile(source, type(api.structured_type(status="success").status))
    logs = study.caller.cart.logs_trial.pinned._load(logs_source)

    def pool(reverse, edit):
        return study._Pool(drive, reverse=reverse, adopt=edit, projections_only=False)

    with study.window.controls.table._sandbox(jq, query_tools=True) as folder:
        return collect(api, logs, folder, template, pool)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "logs-source", "jq", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh directory")
    try:
        sheets = reproduce(args.source, args.logs_source, args.jq)
        blobs = {key: render(sheets[key]) for key in _IDS}
        args.out.mkdir()
        for key, data in blobs.items():
            with (args.out / (key + ".txt")).open("xb") as f:
                f.write(data)
    except Exception:  # noqa: BLE001 - keep upstream errors private
        parser.exit(2, "Could not build paired sheets.\n")
    print(json.dumps({key: sha256(blob).hexdigest() for key, blob in blobs.items()}))


if __name__ == "__main__":
    main()
