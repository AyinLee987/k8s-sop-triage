"""Render fixed tool advice on copies of the FL replies. No model calls or replay of archived tools."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_arguments_repro as upstream
from scripts import tool_coach_replay, trajectory_cost
from triage import coach_feedback as feedback
from triage import holmes_io


def _require(ok):
    if not ok:
        raise ValueError("unexpected tool message comparison")


def _reject(request, message, mode):
    try:
        feedback.visible(request, message, mode=mode)
    except ValueError:
        return
    raise ValueError("unexpected acceptance")


def audit(raw, result_type, *, render=None, mode=feedback.MODE):
    """The stored outcome can block export but cannot supply advice."""
    _require(mode in feedback.MODES)
    with_arguments = mode == feedback.ARGUMENT_MODE
    reference = tool_coach_replay.review(raw, query_arguments=with_arguments, feedback_only=True)
    messages = holmes_io.history(raw)
    expected = {item["call"]: item for item in reference["rows"]}
    if with_arguments:
        for item in reference["query_arguments"]["rows"]:
            _require(item["call"] not in expected)
            expected[item["call"]] = item
    requests = {r["id"]: r for m in messages if m["role"] == "assistant" for r in m.get("tool_calls") or ()}
    positions = {m["tool_call_id"]: i for i, m in enumerate(messages) if m["role"] == "tool"}
    _require(len(requests) == len(positions) == len(raw["tool_calls"]))
    cleaned = list(messages)
    rows = []
    for call_no, saved in enumerate(raw["tool_calls"], 1):
        cid = saved["tool_call_id"]
        pos = positions[cid]
        request, original = requests[cid], messages[pos]
        call = result_type.model_validate(saved)
        client = deepcopy(call.to_client_dict())
        before = deepcopy(call.to_llm_message())
        _require(all(holmes_io._same_json(original.get(k), v) for k, v in before.items()))
        _require(not feedback.marked(original))
        shown = feedback.trial(request, call, mode=mode)
        if render is not None:
            _require(holmes_io._same_json(render(request, call), shown or before))
        _require(holmes_io._same_json(client, call.to_client_dict()))
        _require(holmes_io._same_json(before, call.to_llm_message()))
        check = expected.pop(call_no, None)
        _require(bool(shown) == bool(check))
        if not shown:
            restored, changed = feedback.visible(request, original, mode=mode)
            _require(not changed and restored is original)
            continue
        _require(check["also_localized"] and feedback.supports_hint(request, original, saved, mode=mode))
        note = feedback.hint(request, original, mode=mode)
        _require(note and note.isascii())
        rendered = call.to_llm_message(extra_metadata={feedback.KEY: note}, supports_vision=False)
        _require(holmes_io._same_json(rendered, shown))
        _require(holmes_io._same_json(client, call.to_client_dict()))
        view = {**original, **shown}
        restored, changed = feedback.visible(request, view, mode=mode)
        _require(changed and holmes_io._same_json(restored, original))
        cleaned[pos] = restored
        _reject(request, original, mode)
        _reject(request, {**view, "content": " " + view["content"]}, mode)
        _reject(request, call.to_llm_message(extra_metadata={feedback.KEY: note + "!"}), mode)
        _reject(request, {**view, feedback.KEY: note}, mode)
        if check["code"] == "query_unquoted":
            _require(not feedback.bound(request, original, saved))
            _require(feedback.visible(request, original) == (original, False))
            _reject(request, view, feedback.MODE)
        added = len(shown["content"].encode("utf8")) - len(before["content"].encode("utf8"))
        uses = sum(m["role"] == "assistant" for m in messages[pos + 1 :])
        _require(added > 0 and uses == reference["turns"] - check["visible_from"] + 1)
        rows.append(
            {
                "call": call_no,
                "code": check["code"],
                "visible_from": check["visible_from"],
                "bytes": added,
                "appearances": uses,
            }
        )
    _require(not expected and holmes_io._same_json(cleaned, messages))
    return {"messages": len(requests), "rows": rows}


def reproduce(source, *, render=None, mode=feedback.MODE):
    api = upstream.load(source)
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in files) == trajectory_cost.FILES)
    hints = []
    messages = 0
    for path in files:
        record = audit(holmes_io.read_response(path), api.result_type, render=render, mode=mode)
        hints.extend({"run": path.stem, **item} for item in record["rows"])
        messages += record["messages"]
    summary = {
        "runs": len(files),
        "messages": messages,
        "unchanged": messages - len(hints),
        "hints": len(hints),
        "with_hints": len({item["run"] for item in hints}),
        "by_code": dict(sorted(Counter(item["code"] for item in hints).items())),
        "new_bytes": sum(item["bytes"] for item in hints),
        "carried_bytes": sum(item["bytes"] * item["appearances"] for item in hints),
        "rejected_controls": 4 * len(hints) + sum(item["code"] == "query_unquoted" for item in hints),
    }
    return {"version": 1, "sha": upstream.SHA, "mode": mode, "summary": summary, "hints": hints}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--query-arguments", action="store_true", help="test the isolated v2 serializer")
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output file")
    try:
        report = reproduce(args.source, mode=feedback.ARGUMENT_MODE if args.query_arguments else feedback.MODE)
        data = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(data)
    except Exception:  # noqa: BLE001 - prevent errors from revealing local content
        parser.exit(2, "Cannot verify pinned code, message bindings or output.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
