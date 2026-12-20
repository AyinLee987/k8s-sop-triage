"""Do two same-looking follow-up pages support the same answer after a restart?"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from contextlib import nullcontext
from itertools import product
from pathlib import Path
from types import SimpleNamespace

from scripts import log_delivery_repro as lab
from triage import drift_prompt, holmes_io, log_preview, log_window_batch
from triage.redecision import require

_MODES = ("off", "all", "fractional", "sources")
_ORDER = "parcel-913"
_QUESTION = """前端发货请求 parcel-913 在 2025-01-01T00:00:00.500Z 到 00:00:00.830Z（含两端）经历一次容器重启。
请交接该段内发货重试次数及 attempt_id。只计 event=retry，同一编号多条记录算一次。
此工单只有同一 Pod 的当前实例及前一实例两个静态文件。每个文件若读取成功，会取到该文件全部行再按条件筛选，未读到的文件内容未知。正文时刻与容器时间一致，精度为毫秒。"""
_PAIR = ((500, 830), (0, 1000))


def _row(ms, event, code):
    return ms, json.dumps(
        {"at": lab.pinned._at(ms), "request": _ORDER, "event": event, "attempt_id": code},
        separators=(",", ":"),
    )


def current(distinct):
    return lab.stages.Case(
        (
            _row(641, "retry", "t54"),
            _row(695, "failed", "t54"),
            _row(729, "retry", "r18" if distinct else "t54"),
        ),
        include=_ORDER,
        limit=20,
    )


def _wire(sample):
    return "\n".join(f"[{lab.stages.POD}/server] {lab.pinned._at(ms)} {text}" for ms, text in sample.rows)


def _prior(sample):
    return _wire(lab.stages.Case((_row(512, "retry", "n73"),)))


def _options(state):
    require(state in ("failed", "empty", "row"))
    return {
        "synthetic_input": _wire,
        "previous_input": _prior if state == "row" else None,
        "previous_failure": "private-error\n" + _prior(None) if state == "failed" else None,
    }


def issued(source, mode, history, previous, sample, span, state, *, precise=False):
    """No labels enter the assistant draft. The first page is never edited again."""
    options = _options(state)
    api, worker, schema = lab._environment(
        source, mode != "off", window_bounds=True, precise=precise, **options
    )
    params = lab.trial._params(schema, sample, *span).model_dump()
    key = f"lookup-{len(previous) + 1}"
    fn = {"name": "fetch_pod_logs", "arguments": json.dumps(params)}
    request = lab._Request(id=key, function=SimpleNamespace(**fn))
    h = [*history, {"role": "assistant", "tool_calls": [{"id": key, "type": "function", "function": fn}]}]
    watch = log_window_batch.WindowBatch(
        h, fractional_only=mode in ("fractional", "sources"), source_status=mode == "sources"
    )
    reads = []
    worker.data = (sample, False, reads, None)
    worker.budget = 50000
    trace = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lab.upstream._ignore)))
    call, ticket = watch.invoke(
        api.invoke, tool_to_call=request, previous_tool_calls=previous, trace_span=trace
    )
    msg = call.to_llm_message()
    require(sorted(reads) == [False, True] and not call.result.error)
    watch.accept(call, ticket, msg)
    h.append(msg)
    visible = watch.input(h, compacted=False)
    require(holmes_io._same_json(visible[:-1], h[:-1]) and visible[-1]["content"].startswith(msg["content"]))
    note = visible[-1]["content"][len(msg["content"]) :]
    require("private" not in note and "private-error" not in str(msg))
    return h, [*previous, call.to_client_dict()], visible, note


def handoff(source, mode, distinct, state):
    sample = current(distinct)
    h = [{"role": "user", "content": _QUESTION}]
    clients = []
    inputs = []
    notes = []
    for bounds, prior in zip(_PAIR, ("failed", state), strict=True):
        h, clients, visible, note = issued(source, mode, h, clients, sample, bounds, prior)
        inputs.append(visible)
        notes.append(note)
    require(drift_prompt._clean(h))
    expected = {"t54"} | ({"r18"} if distinct else set()) | ({"n73"} if state == "row" else set())
    require(clients[0]["result"]["status"] == "no_data")
    body, footer = log_preview.split_output(clients[-1]["result"]["data"])
    events = [json.loads(s) for s in body.splitlines()]
    require(footer and len(events) == 3 + int(state == "row"))
    require(
        all(e["request"] == _ORDER and lab.pinned._at(500) <= e["at"] <= lab.pinned._at(830) for e in events)
    )
    require({e["attempt_id"] for e in events if e["event"] == "retry"} == expected)
    return SimpleNamespace(
        history=h,
        wire=json.dumps(clients, allow_nan=False),
        inputs=inputs,
        notes=notes,
        lower=tuple(sorted(expected)),
        exact=state != "failed",
    )


def _collisions(pages):
    groups = defaultdict(list)
    for row in pages:
        groups[json.dumps(row.inputs, ensure_ascii=False)].append((row.exact, row.lower))
    return sum(len(group) for group in groups.values() if len(set(group)) > 1)


def _controls(source, mode):
    case = lab.stages.Case
    a = _row(620, "retry", "s31")
    checks = {
        "no_source": case((), include=_ORDER),
        "text": case((a,), include="absent"),
        "exclude": case((a,), include=_ORDER, exclude="retry"),
        "limit": case((a, a), include=_ORDER, limit=1),
        "time": case((_row(1500, "retry", "s31"),), include=_ORDER),
        "visible": case((a,), include=_ORDER),
    }
    outcomes = {}
    for name, sample in checks.items():
        h, clients, received, note = issued(source, mode, [], [], sample, _PAIR[1], "failed")
        raw, base, _, _ = issued(source, "off", [], [], sample, _PAIR[1], "failed")
        require(holmes_io._same_json(h, raw) and json.dumps(clients) == json.dumps(base))
        require(note == "" or received[-1]["content"].endswith(note))
        outcomes[name] = "前一容器读取失败" in note
    return outcomes


def run(source):
    stats = {}
    baseline = {}
    for mode in _MODES:
        counts = Counter()
        pairs = []
        for distinct, state in product((False, True), ("failed", "empty", "row")):
            row = handoff(source, mode, distinct, state)
            plain = baseline.setdefault((distinct, state), row)
            require(row.wire == plain.wire and holmes_io._same_json(row.history, plain.history))
            require(("显示上限前有 3 行" in row.notes[0]) == (mode != "off"))
            if state != "row":
                pairs.append(row)
                counts["resolved"] += int(row.exact)
                counts["first_failure_visible"] += "前一容器读取失败" in row.notes[0]
                counts["followup_failure_visible"] += "前一容器读取失败" in row.notes[1]
            else:
                require("n73" in row.history[-1]["content"])
            counts["handoffs"] += 1
        for failed, empty in zip(pairs[::2], pairs[1::2], strict=True):
            require(
                failed.wire == empty.wire and failed.history == empty.history and failed.lower == empty.lower
            )
        stats[mode] = {
            **counts,
            "conflicting_inputs": _collisions(pairs),
            "followup_notes": _controls(source, mode),
        }
    require(stats["sources"]["followup_failure_visible"] == 2 and stats["sources"]["conflicting_inputs"] == 0)
    require(all(stats["sources"]["followup_notes"].values()))
    require(stats["fractional"]["conflicting_inputs"] == stats["off"]["conflicting_inputs"] == 4)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
