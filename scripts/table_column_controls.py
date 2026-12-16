"""Verify fixed kubectl printer results through the pinned Holmes table script and local column checker."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls
from scripts import table_selector_controls as table
from triage import (
    holmes_io,
    log_precision,
    table_columns,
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


def _params(item):
    return {**_SCOPE, "columns": item["columns"], "kind": item["kind"], "filter_pattern": None}


def _reply(folder, template, item):
    # Only the twelve fixed cases from _load reach this boundary. The function
    # reads the two streams from files, without interpolating them in the script.
    assignments = _params(item)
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


def _history(*turns):
    messages = [{"role": role, "content": "synthetic"} for role in ("system", "user")]
    calls = []
    for number, (item, reply) in enumerate(turns, 1):
        params, data = _params(item), json.dumps(reply)
        header = {"tool_name": _TOOL, "tool_call_id": f"table-{number}"}
        token = header["tool_call_id"]
        calls.append({**header, "result": {"params": params, "status": "success", "data": data}})
        args = json.dumps(params)
        request = {"id": token, "type": "function", "function": {"name": _TOOL, "arguments": args}}
        echo = tool_evidence._ECHO + args + tool_evidence._END + tool_evidence._META + json.dumps(header)
        messages.append({"role": "assistant", "content": "", "tool_calls": [request]})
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


def _check_reply(item, reply):
    error = item["stderr"].rstrip("\n") or None
    header, *rows = item["stdout"].splitlines()
    _require((error is not None) == (item["variant"] == "original"))
    _require(len(rows) == (0 if error else 2))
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
    _require(len(plans) == 1 and plans[0].params == _params(repaired[0]))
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
            _require(row["action"] == ("verify" if mode == "repaired" else "preview"))
        results[mode] = {"rows": reply["count"], "target_complete": _target(item["kind"], reply)}
    return results


def _matrix(folder, template, items):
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
    return {"summary": summary, "cases": cases}


def reproduce(source, jq, printer):
    items = _load(printer)
    template = table._template(source)
    with table._sandbox(jq) as folder:
        report = _matrix(folder, template, items)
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
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        report = reproduce(args.source, args.jq, args.printer)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(encoded)
    except (ValueError, OSError, TypeError, KeyError, IndexError, subprocess.SubprocessError):
        cli.exit(2, "Cannot verify table controls or output file.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
