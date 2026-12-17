"""Generate complementary reader sheets from fresh controlled GetQuote tool replies."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from experiments.business import quote_batch
from scripts import (
    coach_dispatch,
    log_window_repro,
    quote_batch_trial,
    quote_probe_dispatch,
)
from triage import (
    holmes_io,
    quote_batch_review,
    quote_grouped,
    quote_statement,
    quote_targets,
)

# Six distinct complete panels and two disjoint *captures* with partial
# replies. No page is shown in both formats to the same reader.
_ORDER = (5, 6, 1, 8, 3, 2, 7, 0)
_GROUPED_A = {1, 3, 6, 8}
_RULES = """逐页独立作答。每页调用 #1 已准确配对列出的所有前端请求。它们都是 GET /cart 返回 500，调用 GetQuote 收到 Unimplemented。补查 #2 只涵盖 rows 中出现的请求。请求编号仅在页内有意义。读者不能跨页补齐未查项目。
本次均为同次唯一尝试、一次到达。每个接收端只注册一个服务。handled 为报价方法进入次数。四处返回按 method_return、dispatch_return、inner_client、caller 排列。若未进入方法，则不能说该方法返回了错误。若相关返回记录不完整，也不能据此确认从未恢复。判定恢复须有相邻实测的 Unimplemented 后接 OK。
每页依序核对五句。只有所有请求都已查且均支持时答 "T"。只要一笔明确反驳，就提交前端列表顺序最早的反例，写为 [请求标识,回包行号,组内序号]，行号按 rows 列表从 1 开始，组内序号按 requests 列表从 1 开始，单笔行的组内序号为 1。其余情况答 "?"。只返回一个 JSON 对象，各页编号映射到五个答案的数组。
"""


def _require(valid):
    if not valid:
        raise ValueError("invalid synthetic reader trial")


def _page(api, logs, group, partial, grouped):
    session = quote_probe_dispatch.BatchSession(api, logs, group["lines"])
    session.frontend()
    (source,) = quote_targets.fresh(session.messages)
    targets = source.targets[:4] if partial else source.targets
    ids = [t.request for t in targets]
    read = quote_batch_trial._reader(group)

    def fetch(keys):
        result = read(keys)
        return quote_grouped.pack(keys, result) if grouped else result

    result = session.batch(ids, fetch)
    rows = quote_grouped.unpack(ids, result)[0] if grouped else result
    _require(session.reads == 2 and quote_batch_review.review(targets, rows))
    _require(all(t.request == f"example-{i}" for i, t in enumerate(source.targets, 1)))
    return {"frontend": [t.request for t in source.targets], "rows": result["rows"]}, rows


def collect(api, logs, panels):
    quote_batch._validate(panels)
    sheets = {"A": {}, "B": {}}
    for number, index in enumerate(_ORDER, 1):
        label = f"Q{number}"
        prior = None
        for letter, sheet in sheets.items():
            grouped = (index in _GROUPED_A) == (letter == "A")
            task, rows = _page(api, logs, panels[index], index in (3, 5), grouped)
            by_id = {r["request"]: r for r in rows["rows"]}
            _require(prior is None or holmes_io._same_json(prior, by_id))
            prior = by_id
            sheet[label] = task
    _require(not api.counts.errors and not api.counts.backend_calls)
    return sheets


def render(sheet):
    header = _RULES + "\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(quote_statement.CLAIMS.values(), 1))
    return (
        header
        + "\n\n"
        + "\n\n".join(
            key + "\n" + json.dumps(row, allow_nan=False, separators=(",", ":")) for key, row in sheet.items()
        )
        + "\n"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("source", "logs-source", "frontend", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        sheets = collect(
            coach_dispatch._dispatcher(args.source),
            log_window_repro._load(args.logs_source),
            quote_batch.capture(args.frontend),
        )
        args.out.mkdir()
        for letter, sheet in sheets.items():
            with (args.out / (letter + ".txt")).open("x", encoding="utf8", newline="\n") as f:
                f.write(render(sheet))
    except Exception:  # noqa: BLE001 - suppress tool output and paths
        parser.exit(2, "Cannot prepare linked reader sheets.\n")


if __name__ == "__main__":
    main()
