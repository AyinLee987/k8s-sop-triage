"""Verify fixed kubectl printer results through the pinned Holmes table script and local column checker."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls
from scripts import table_selector_controls as table
from triage import (
    holmes_io,
    log_precision,
    table_columns,
    table_dispatch,
    tool_checklist,
    tool_evidence,
)

_DIGEST = "dabc811807690c844515dad8586403f9c80345889e44196f6c88385884280e51"
_SCOPE = {"namespace": "boutique", "field_selector": None, "label_selector": None}
_TOOL = "kubernetes_tabular_query"
_STUB = r"""
kubectl() {
    if [[ $1 == api-resources ]]; then
        if [[ $2 == --namespaced=true ]]; then echo services; echo endpointslices; fi
        return 0
    fi
    printf '%s\n' "$@" >> invoked
    cat printer-out
    cat printer-err >&2
    [[ ! -s printer-err ]]
}
"""


def _require(ok):
    if not ok:
        raise ValueError("unexpected table column control")


def _load(path):
    _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 4096)
    payload = path.read_bytes().replace(b"\r\n", b"\n")
    _require(hashlib.sha256(payload).hexdigest() == _DIGEST)
    return holmes_io.parse_json(payload)


def _params(item, pattern=None):
    return {**_SCOPE, "columns": item["columns"], "kind": item["kind"], "filter_pattern": pattern}


def _reply(folder, template, item, *, pattern=None):
    _require(pattern is None or any(pattern == rule[0] for rule in _filters(item)))
    return _fixture_reply(folder, template, item, pattern)


def _fixture_reply(folder, template, item, pattern):
    """Callers supply only fixed columns and patterns. Printer data is read from files."""
    assignments = _params(item, pattern)
    assignments['namespace if namespace is string else ""'] = assignments.pop("namespace")
    script = table._substitute(template, assignments)
    with tempfile.TemporaryDirectory(dir=folder) as cwd:
        path = Path(cwd)
        (path / "printer-out").write_bytes(item["stdout"].encode())
        (path / "printer-err").write_bytes(item["stderr"].encode())
        run = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-s"],
            input=(_STUB + script).encode(),
            capture_output=True,
            env={"PATH": str(folder), "HOME": cwd, "TMPDIR": cwd, "LANG": "C"},
            cwd=cwd,
            timeout=10,
            check=True,
        )
        _require(not run.stderr)
        sent = (path / "invoked").read_text(encoding="utf8").splitlines()
        _require(sent == ["get", item["kind"], "-n", "boutique", "-o", "custom-columns=" + item["columns"]])
    return holmes_io.parse_object(run.stdout)


def _assistant(token, args):
    request = {"id": token, "type": "function", "function": {"name": _TOOL, "arguments": args}}
    return {"role": "assistant", "content": "", "tool_calls": [request]}


def _history(*turns, pattern=None):
    messages = [{"role": role, "content": "synthetic"} for role in ("system", "user")]
    calls = []
    for number, (item, reply) in enumerate(turns, 1):
        params, data = _params(item, pattern), json.dumps(reply)
        header = {"tool_name": _TOOL, "tool_call_id": f"table-{number}"}
        token = header["tool_call_id"]
        calls.append({**header, "result": {"params": params, "status": "success", "data": data}})
        args = json.dumps(params)
        echo = tool_evidence._ECHO + args + tool_evidence._END + tool_evidence._META + json.dumps(header)
        messages.append(_assistant(token, args))
        messages.append({"role": "tool", "tool_call_id": token, "name": _TOOL, "content": echo + data})
    final = '{"root_causes":[]}'
    messages.append({"role": "assistant", "content": final})
    return {
        "prompt_version": "v4",
        "result": final,
        "num_llm_calls": len(turns) + 1,
        "num_compactions": 0,
        "messages": messages,
        "tool_calls": calls,
    }


def _check_reply(item, reply, *, indices=None):
    error = item["stderr"].rstrip("\n") or None
    header, *rows = item["stdout"].splitlines()
    _require((error is not None) == (item["variant"] == "original"))
    _require(len(rows) == (0 if error else 2))
    if indices is not None:
        rows = [rows[i] for i in indices]
    expected = {
        "scope": _SCOPE,
        "notes": [],
        "count": len(rows),
        "header": None if error else header,
        "stderr": error,
        "rows": rows,
    }
    _require(holmes_io._same_json(expected, reply))


def _target(kind, reply):
    # Only these fixtures have space-free values and fixed column order.
    # Check the requested resource, not the other, intact row.
    service = kind == "services"
    name, values = ("frontend", ["80,443", "store"]) if service else ("edge-a", ["frontend"])
    if not reply["rows"]:
        return False
    fields = reply["rows"][0].split()
    _require(fields[0] == name)
    return fields[1:] == values


def _evaluate(group):
    original, _dropped, repaired = group
    base = _history(original)
    plans = table_columns.proposals(base)
    service = original[0]["kind"] == "services"
    _require(len(plans) == 1 and plans[0].params == (_params(repaired[0]) if service else None))
    _require(plans[0].summary["action"] == ("preview" if service else "manual"))
    _require(plans[0].summary["later"] == [])
    results = {}
    for item, reply in group:
        mode = item["variant"]
        if mode != "original":
            view = tool_checklist.inspect(_history(original, (item, reply)))
            _require(view["state"] == "ready" and len(view["rows"]) == 1)
            row = view["rows"][0]
            expected = {"call": 2, "turn": 2, "visible_from": 3, "relation": mode, "count": 2}
            _require(row["column_review"]["later"] == [expected])
            _require(
                row["action"] == ("verify" if mode == "repaired" else ("preview" if service else "manual"))
            )
        results[mode] = {"rows": reply["count"], "target_complete": _target(item["kind"], reply)}
    return results


def _filters(item):
    """Fixture-only patterns, with the expected printer row indices in each arm."""
    name, other, value = (
        ("frontend", "internal", "store") if item["kind"] == "services" else ("edge-a", "edge-b", "frontend")
    )
    return (
        (value, (), (0,) if item["case"].endswith("_complete") else ()),
        (f"^{name}$", (0,), ()),
        (f"^{other}$|^{name} +", (1,), (0,)),
        (f"^{name}", (0,), (0,)),
    )


def _before(original, error, dropped, repaired, pattern):
    # No completed follow-up, flattened calls, or final answer go into the planner.
    prefix = _history((original, error), pattern=pattern)["messages"][:-1]

    def decide(item):
        return table_dispatch.plan([*prefix, _assistant("table-2", json.dumps(_params(item, pattern)))])

    plans = decide(dropped)
    _require(len(plans) == 1 and not decide(repaired))
    plan = plans[0]
    preview = original["kind"] == "services" and not pattern
    expected = {
        "issued": 2,
        "prior_issued": 1,
        "visible_from": 2,
        "turn": 2,
        "columns": [2, 3] if original["kind"] == "services" else [2],
        "issue": "service_columns" if original["kind"] == "services" else "service_label",
        "action": "preview" if preview else "verify",
        "text_filter": bool(pattern),
    }
    _require(holmes_io._same_json(plan.summary, expected))
    _require(holmes_io._same_json(plan.params, _params(repaired) if preview else None))
    return plan.summary["action"]


def _filtered_pair(folder, template, items, rule):
    original, dropped, repaired = items
    pattern, before, after = rule
    error = _reply(folder, template, original, pattern=pattern)
    _check_reply(original, error)
    action = _before(original, error, dropped, repaired, pattern)

    def identities(item, indices):
        reply = _reply(folder, template, item, pattern=pattern)
        _check_reply(item, reply, indices=indices)
        return [line.split()[0] for line in reply["rows"]]

    left = identities(dropped, before)
    right = identities(repaired, after)
    if left == right:
        effect = "unchanged"
    elif len(left) == len(right):
        effect = "switched"
    else:
        effect = "gained" if len(right) > len(left) else "lost"
    return action, effect


def _dispatch(folder, template, groups):
    actions = Counter()
    effects = Counter()
    for group in groups.values():
        original, dropped, repaired = items = tuple(item for item, _ in group)
        actions[_before(original, group[0][1], dropped, repaired, None)] += 1
        for rule in _filters(original):
            action, effect = _filtered_pair(folder, template, items, rule)
            actions[action] += 1
            effects[effect] += 1
    _require(actions == {"preview": 2, "verify": 18})
    _require(effects == {"gained": 2, "lost": 4, "switched": 4, "unchanged": 6})
    return {**actions, "already_fixed": sum(actions.values()), "filtered": dict(effects)}


def _matrix(folder, template, items, *, check_dispatch=False):
    groups = {}
    for item in items:
        reply = _reply(folder, template, item)
        _check_reply(item, reply)
        groups.setdefault(item["case"], []).append((item, reply))
    cases = {key: _evaluate(group) for key, group in groups.items()}
    for kind in ("service", "slice"):
        complete, missing = (groups[kind + suffix] for suffix in ("_complete", "_missing"))
        for i in range(3):
            _require(holmes_io._same_json(complete[i][1], missing[i][1]) == (i != 2))
        _require(cases[kind + "_complete"]["repaired"]["target_complete"])
        _require(not cases[kind + "_missing"]["repaired"]["target_complete"])
    summary = {
        "cases": len(cases),
        "calls": len(items),
        "original_errors_with_stdout_header": sum(bool(item["stdout"] and item["stderr"]) for item in items),
        "dropped_complete": sum(case["dropped"]["target_complete"] for case in cases.values()),
        "repaired_complete": sum(case["repaired"]["target_complete"] for case in cases.values()),
    }
    _require(
        summary
        == {
            "cases": 4,
            "calls": 12,
            "original_errors_with_stdout_header": 4,
            "dropped_complete": 0,
            "repaired_complete": 2,
        }
    )
    report = {"summary": summary, "cases": cases}
    if check_dispatch:
        report["dispatch"] = _dispatch(folder, template, groups)
    return report


def reproduce(source, jq, printer, *, check_dispatch=False):
    items = _load(printer)
    template = table._template(source)
    with table._sandbox(jq) as folder:
        report = _matrix(folder, template, items, check_dispatch=check_dispatch)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": log_precision.SHA,
        "jq_version": endpoint_controls._VERSION,
        "printer_sha256": _DIGEST,
        **report,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "jq", "printer", "out"):
        cli.add_argument("--" + name, type=Path, required=True)
    cli.add_argument(
        "--check-dispatch", action="store_true", help="also test the pending requests and 16 text filters"
    )
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        options = {"check_dispatch": True} if args.check_dispatch else {}
        report = reproduce(args.source, args.jq, args.printer, **options)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(encoded)
    except (ValueError, OSError, TypeError, KeyError, IndexError, subprocess.SubprocessError):
        cli.exit(2, "Cannot verify table controls or output file.\n")
    print(json.dumps(report["summary"]))
    if args.check_dispatch:
        print(json.dumps(report["dispatch"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
