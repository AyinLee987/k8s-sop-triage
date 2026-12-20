"""Replay reader overlap through the pinned stream and limiter with local logs and model replies."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import cart_changing_logs as lab
from scripts import cart_context_replay as context
from scripts import cart_stream_dispatch as loop
from triage import drift_prompt, holmes_io, log_preview
from triage.redecision import require


def _cases():
    # Use a literal filter so a fractional time check is also possible on the first read.
    both = lab.Read("a", "aa", previous="a", include_get=True)
    single = lab.Read("aa", "aa", include_get=True)
    limited = lab.Read("a", "a", previous="a", include_get=True, tail=True)
    failed = lab.Read("a", "a", previous=None, include_get=True)
    later = lab.Read("t", "at", previous="a", include_get=True)
    changed = lab.Read("s", "as", previous="a", include_get=True)
    # Each expected value counts complete pairs on the page. None means no overlap claim.
    return {
        "split_first": ((both, 1), (single, None)),
        "split_second": ((single, None), (both, 1)),
        "limited_and_failed": ((limited, 0), (failed, None)),
        "different_ms_and_body": ((later, None), (changed, None)),
    }


def _drive(source, program, exchange, case, enabled):
    api, worker, schema = lab.lab._environment(
        source,
        enabled,
        window_bounds=True,
        synthetic_input=lab.delivery.wire,
        previous_input=lambda c: c.spec.prior(c),
        previous_failure=lambda c: "unavailable" if c.spec.previous is None else None,
    )
    spec = loop.Box(first=case[0][0], second=case[1][0])
    actor = exchange(spec, worker, schema, None, "normal")
    end = actor.drive((program, program), api)
    require(end.event == "end" and end.data["content"] == "done" and not actor.issuer)
    require(len(actor.inputs) == 3 and len(actor.reads) == 2)
    require(actor.starts == ["read-1", "read-2"] == [r["tool_call_id"] for r in actor.results])
    require(all(sorted(v) == [False, True] for v in actor.reads.values()))
    for result, (read, _) in zip(actor.results, case, strict=True):
        body, footer = log_preview.split_output(result["result"]["data"])
        require(footer and body.splitlines() == [lab.line(k)[1] for k in read.displayed])
    return actor


def _check(before, after, case, stats):
    require(json.dumps(before.results, allow_nan=False) == json.dumps(after.results, allow_nan=False))
    for field in ("history", "counted", "outputs", "reads"):
        require(holmes_io._same_json(getattr(before, field), getattr(after, field)))
    require(holmes_io._same_json(before.inputs[0], after.inputs[0]))
    for turn, (read, shown) in enumerate(case, 1):
        old, new = before.inputs[turn], after.inputs[turn]
        # Neither the earlier note nor any other change may reach the following completion.
        require(holmes_io._same_json(old[:-1], new[:-1]))
        require(old[-1]["role"] == "tool" and old[-1]["tool_call_id"] == f"read-{turn}")
        body = old[-1]["content"]
        require(new[-1]["content"].startswith(body))
        note = new[-1]["content"][len(body) :]
        expected = {**old[-1], "content": body + note}
        expected.pop("token_count", None)
        require(holmes_io._same_json(expected, new[-1]))
        mark = drift_prompt._READER_GUIDE
        require(note.startswith(f"\n\n{mark}第 {turn} 轮 #{turn}。") and note.count(mark) == 1)
        status = "前一容器读取失败" if read.previous is None else "默认及前一容器查询均成功"
        require(status in note)
        require(("筛选起止比请求分别早 500、500 毫秒" in note) == (turn == 1 and not read.tail))
        require(("筛选前有" in note) == ("不能据此直接去重" in note) == (shown is not None))
        if shown is not None:
            require(note.count(f"筛选前有 1 对，本页有 {shown} 对") == 1)
        require(all(word not in note for word in ("frontend", "read-", "one", "/cart", "http.req")))
        size = len(note.encode())
        require(0 < size <= 1024)
        stats["max_added_bytes"] = max(stats["max_added_bytes"], size)
        stats.update(source_notes=1, overlap_notes=shown is not None, hidden_pairs=shown == 0)


def run(source, limiter):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    plain = loop._compile(source, False)
    observed = loop._compile(
        source, False, window_bounds=True, window_sources=True, window_fractional_only=True
    )
    counts, stats = Counter(), Counter()
    exchange = context.exchange(context.bind(limiter.read_bytes()), counts)
    references = {}
    for name, case in _cases().items():
        before = _drive(source, plain, exchange, case, False)
        after = _drive(source, observed, exchange, case, True)
        _check(before, after, case, stats)
        references[name] = before
    # Swapping the source of the second copy is invisible in both serialized tool results.
    context.check_unchanged(references["split_first"], references["split_second"])
    require(counts["limits"] == 6 * len(references))
    require(counts["new_lists"] == counts["new_dicts"] == counts["nonempty"] == 4 * len(references))
    return {"paired_streams": len(references), **stats, "limiter": counts, "live_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--limiter", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.source, args.limiter), sort_keys=True))
