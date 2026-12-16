"""Pinned Holmes query dispatcher and YAML with fixed synthetic bodies, no model or Kubernetes client."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import textwrap
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import coach_dispatch, endpoint_controls
from scripts import log_arguments_repro as upstream
from scripts import table_selector_controls as table
from triage import coach_feedback, holmes_io, query_arguments, query_review

_COLUMNS = "NAME:.metadata.name,PHASE:.status.phase"
_PHASE = "PHASE:.status.phase"
_EXPR = ".items[] | {name: .metadata.name, phase: .status.phase}"
_NAME = ".items[].metadata.name"
_TOOL = {kind: name for name, kind in query_review.TOOLS.items()}
_FIELD = {"table": "filter_pattern", "jq": "label_selector"}
_STUB = r"""
kubectl() {
    printf '%s\0' "$@" >> invoked
    case "$1 $2" in
        "api-resources --no-headers") echo 'pods po v1 true Pod' ;;
        "api-resources --namespaced=false") echo nodes ;;
        "get --raw") cat resources ;;
        "get pods") cat resources ;;
        "get ") echo "error: the server doesn't have a resource type \"\"" >&2; return 1 ;;
        *) return 2 ;;
    esac
}
"""


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic query dispatch")


def _params(kind, *, changed=False):
    base = {"kind": "pods", "namespace": "boutique", "field_selector": None}
    if kind == "table":
        return dict(
            base, label_selector=None, columns=_PHASE if changed else _COLUMNS, filter_pattern="Pending|Failed"
        )
    _require(kind == "jq")
    return dict(base, label_selector="tier=demo", jq_expr=_NAME if changed else _EXPR)


def _broken(kind, *, different=False):
    params = _params(kind, changed=different)
    value = params[_FIELD[kind]]
    return json.dumps(params).replace(json.dumps(value), value)


def _compact(params):
    return {k: v for k, v in params.items() if v is not None}


def _fixture(kind, params, complete):
    """Check the actual argument vector including the empty resource name and raw selector URL."""
    fixed = _params(kind)
    reduced = _params(kind, changed=True)
    _require(type(complete) is bool and params in ({}, _compact(fixed), _compact(reduced)))
    if kind == "jq":
        argv = ["api-resources", "--no-headers"]
        if params:
            argv.extend(
                ["get", "--raw", "/api/v1/namespaces/boutique/pods?limit=500&labelSelector=tier%3Ddemo"]
            )
        pod = {"metadata": {"name": "north", "labels": {"tier": "demo"}}}
        if complete:
            pod["status"] = {"phase": "Pending"}
        return argv, json.dumps({"metadata": {}, "items": [pod]})
    if not params:
        return ["get", "", "--all-namespaces", "-o", "custom-columns="], ""
    columns = params["columns"]
    argv = [
        "api-resources",
        "--namespaced=false",
        "-o",
        "name",
        "get",
        "pods",
        "-n",
        "boutique",
        "-o",
        "custom-columns=" + columns,
    ]
    phase = "Pending" if complete else "Running"
    if columns == _COLUMNS:
        return argv, f"NAME PHASE\nnorth {phase}\nsouth Running\n"
    return argv, f"PHASE\n{phase}\nRunning\n"


def _reply(folder, template, kind, params, complete):
    argv, resources = _fixture(kind, params, complete)
    # Parameters absent after coercion render as empty assignments. No input file can supply a query.
    assignments = {k: params.get(k, "") for k in _params(kind)}
    assignments['namespace if namespace is string else ""'] = assignments.pop("namespace")
    script = table._substitute(template, assignments)
    with tempfile.TemporaryDirectory(dir=folder) as cwd:
        path = Path(cwd)
        (path / "resources").write_bytes(resources.encode())
        run = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-s"],
            input=(_STUB + script).encode(),
            capture_output=True,
            env={"PATH": str(folder), "HOME": cwd, "TMPDIR": cwd, "LANG": "C"},
            cwd=cwd,
            timeout=10,
            check=True,
        )
        _require(
            not run.stderr and (path / "invoked").read_bytes() == b"".join(v.encode() + b"\0" for v in argv)
        )
    return run.stdout.decode("utf8").rstrip("\n")


def _templates(source):
    lines = table._verified_lines(source)
    _require(lines[46].strip() == "script: |" and lines[247].strip() == "transformers:")
    return {"jq": textwrap.dedent("\n".join(lines[47:247])) + "\n", "table": table._template(source)}


def _trial(api, kind, run, *, capture=None, mode=None):
    """Use Tool.invoke and parameter coercion, substituting only the query implementation."""
    name = _TOOL[kind]
    params = _params(kind)
    proposal = query_arguments.diagnose(kind, _broken(kind))
    _require(proposal and proposal.params == params and proposal.quoted == json.dumps(params))
    tool = api.tool_type(
        name=name,
        parameters={
            k: {"type": "string", "required": k in ("kind", query_review._FIELD[kind])} for k in params
        },
        get_parameterized_one_liner=lambda _: "",
    )
    reached, outcomes = [], {}

    def invoke(params, context):
        _require(context.tool_name == name)
        reached.append(context.tool_call_id)
        return api.structured_type(status="success", params=params, data=run(params))

    tool._invoke = invoke
    session = api.invoke.__self__
    dispatch_tool = session._invoke_llm_tool_call
    _require(getattr(dispatch_tool, "_coach_feedback_mode", None) == mode)
    executor = session.tool_executor
    original = executor.get_tool_by_name
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))

    def dispatch(label, text, *prefix, blocked=False):
        request = {"id": label, "function": {"name": name, "arguments": text}}
        prior = [client for _, _, client in prefix]
        before = len(reached)
        call = dispatch_tool(coach_dispatch._worker(request), prior, trace_span=span)
        _require(reached[before:] == ([] if blocked else [label]))
        if blocked:
            _require(
                call.result.status.value == "error"
                and call.result.error.startswith("Refusing to run this tool call")
            )
        else:
            _require(call.result.status.value == "success" and not call.result.error)
        outcomes[label] = "executed" if len(reached) > before else "blocked"
        shown, client = call.to_llm_message(), call.to_client_dict()
        if capture is not None:
            capture[label] = deepcopy((request, shown, client))
        if mode is not None:
            shown, _ = coach_feedback.visible(request, shown, mode=mode)
        return request, shown, client

    executor.get_tool_by_name = lambda *a, **kw: tool
    try:
        before = dispatch("before", _broken(kind))
        _require(query_arguments.empty_receipt(*before) and query_arguments.visible(*before[:2]) == proposal)
        outcomes["before"] = "empty_parameters_kind_error"
        dispatch("repeat", _broken(kind), before, blocked=True)
        dispatch("other_invalid", _broken(kind, different=True), before, blocked=True)
        fixed = dispatch("exact", proposal.quoted, before)
        changed = dispatch("changed_projection", json.dumps(_params(kind, changed=True)), before)
        repeated = dispatch("repeat_exact", proposal.quoted, before, fixed)
        dispatch("repeat_compact", json.dumps(_compact(params)), before, fixed, blocked=True)
        _require(reached == ["before", "exact", "changed_projection", "repeat_exact"])
        for step in (fixed, changed, repeated):
            _require(coach_feedback.bound(*step))
        _require(fixed[2]["result"]["data"] == repeated[2]["result"]["data"])
        return before, fixed, changed, outcomes
    finally:
        executor.get_tool_by_name = original


def _followup(kind, complete, before, step):
    trace = coach_dispatch._archive([before, step])
    trace["messages"][-1]["content"] = trace["result"] = '{"root_causes":[]}'
    view = query_arguments.inspect(trace)
    _require(view["state"] == "ready" and len(view["rows"]) == 1)
    (row,) = view["rows"]
    relation = step[0]["id"]
    data = holmes_io.parse_object(step[2]["result"]["data"])
    changed = relation == "changed_projection"
    if kind == "table":
        expected = ["Pending" if changed else "north Pending"] if complete else []
        values, target = data["rows"], ["north Pending"]
    else:
        record = {"name": "north", "phase": "Pending" if complete else None}
        expected = ["north"] if changed else [record]
        values, target = data["results"], [{"name": "north", "phase": "Pending"}]
    _require(holmes_io._same_json(values, expected))
    link = {
        "call": 2,
        "turn": 2,
        "visible_from": 3,
        "relation": relation,
        "category": "nonempty" if values else "empty",
    }
    _require(row["field"] == _FIELD[kind] and row["later"] == [link])
    return {"rows": len(values), "name_and_phase": values == target}


_LABELS = ("before", "repeat", "other_invalid", "exact", "changed_projection", "repeat_exact", "repeat_compact")
_BRANCHES = (
    ("before", "repeat"),
    ("before", "other_invalid"),
    ("before", "exact"),
    ("before", "changed_projection"),
    ("before", "exact", "repeat_exact"),
    ("before", "exact", "repeat_compact"),
)
_MODE = coach_feedback.ARGUMENT_MODE


def _compare_dispatch(plain, trial):
    """Compare the actual serialized client payload from two independent pinned classes."""
    _require(tuple(plain) == tuple(trial) == _LABELS)
    for label in _LABELS:
        req, before, client = plain[label]
        other, shown, actual = trial[label]
        _require(req["id"] == before["tool_call_id"] == client["tool_call_id"] == label)
        _require(holmes_io._same_json(req, other))
        _require(json.dumps(client, allow_nan=False) == json.dumps(actual, allow_nan=False))
        clean, tagged = coach_feedback.visible(other, shown, mode=_MODE)
        _require(holmes_io._same_json(clean, before) and tagged == (label == "before"))
        if tagged:
            _require(query_arguments.confirmed(req, before, client))


def _branch(records, labels):
    archive = coach_dispatch._archive([records[k] for k in labels])
    archive["messages"][-1]["content"] = archive["result"] = '{"root_causes":[]}'
    return archive


def _compare_branches(plain, trial):
    """A repeat and the independent repair options never share one linear transcript."""
    from triage import coach_experiment, coach_followup, grading_feedback

    for branch in _BRANCHES:
        baseline = _branch(plain, branch)
        variant = _branch(trial, branch) | {coach_experiment.MODE: _MODE}
        _require(not grading_feedback.verified_assignment(baseline))
        _require(
            grading_feedback.verified_assignment(variant)
            == {coach_experiment.MODE: _MODE, coach_experiment.COUNT: 1}
        )
        _require(holmes_io._same_json(baseline["messages"], holmes_io.evidence_history(variant)))
        (row,) = coach_followup.audit(variant, mode=_MODE)["rows"]
        _require(row["code"] == "query_unquoted" and row["action"] == "preview")
        if branch[-1] == "other_invalid":
            _require(not row["later"])
        elif branch[-1] == "repeat":
            (link,) = row["later"]
            _require(link["repeat"] and link["outer_status"] == "error")
        else:
            expected = ["query_" + branch[1]]
            if branch[-1] == "repeat_exact":
                expected.append("query_exact")
            _require([link["evidence"] for link in row["later"]] == expected)


def _study(source, jq, *, with_coach):
    templates = _templates(source)
    api = coach_dispatch._dispatcher(source)
    if with_coach:
        trial = coach_dispatch._dispatcher(source)
        coach_feedback.check_loaded(trial.result_type, trial.structured_type, mode=_MODE)
        coach_feedback.install(type(trial.invoke.__self__), trial.result_type, mode=_MODE)
    cases, dispatches = [], []
    with table._sandbox(jq, query_tools=True) as folder:
        for kind in ("table", "jq"):
            for complete in (True, False):

                def run(params, family=kind, present=complete):
                    return _reply(folder, templates[family], family, params, present)

                plain, tagged = {}, {}
                before, fixed, changed, outcomes = _trial(api, kind, run, capture=plain)
                if with_coach:
                    *_, alternate = _trial(trial, kind, run, capture=tagged, mode=_MODE)
                    _require(outcomes == alternate)
                    _compare_dispatch(plain, tagged)
                    _compare_branches(plain, tagged)
                dispatches.append(outcomes)
                cases.append(
                    {
                        "kind": kind,
                        "target_present": complete,
                        "exact": _followup(kind, complete, before, fixed),
                        "changed_projection": _followup(kind, complete, before, changed),
                    }
                )
    _require(not api.counts.errors and all(d == dispatches[0] for d in dispatches))
    summary = {
        "cases": len(cases),
        "equal_row_counts": sum(r["exact"]["rows"] == r["changed_projection"]["rows"] for r in cases),
        "exact_complete": sum(r["exact"]["name_and_phase"] for r in cases),
        "changed_complete": sum(r["changed_projection"]["name_and_phase"] for r in cases),
    }
    _require(list(summary.values()) == [4, 4, 2, 0])
    if with_coach:
        _require(not trial.counts.errors)
        summary.update(
            requests_per_arm=sum(len(d) for d in dispatches),
            reached_per_arm=sum(v != "blocked" for d in dispatches for v in d.values()),
            blocked_per_arm=sum(v == "blocked" for d in dispatches for v in d.values()),
            hints=len(cases),
            checked_branches=len(_BRANCHES) * len(cases),
        )
    return {
        **({"mode": _MODE} if with_coach else {}),
        "version": 1,
        "holmes_commit": upstream.SHA,
        "jq_version": endpoint_controls._VERSION,
        "synthetic": True,
        "model_calls": 0,
        "summary": summary,
        "verified_dispatch_per_case": dispatches[0],
        "cases": cases,
    }


def reproduce(source, jq):
    return _study(source, jq, with_coach=False)


def compare(source, jq):
    return _study(source, jq, with_coach=True)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--coach-feedback-v2", action="store_true", help="compare the v2 dispatcher against plain")
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        run = compare if args.coach_feedback_v2 else reproduce
        report = run(args.source, args.jq)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(encoded)
    except (
        ValueError,
        OSError,
        TypeError,
        ImportError,
        KeyError,
        IndexError,
        AttributeError,
        subprocess.SubprocessError,
    ):
        cli.exit(2, "Cannot verify the pinned synthetic query controls or create the report.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
