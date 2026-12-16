"""Exercise the pinned post-format truncator with an artificial character allowance, never a model."""

from __future__ import annotations
import __future__

import argparse
import ast
import json
import sys
from math import ceil
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_arguments_repro
from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import log_control, log_feedback, log_funnel, log_preview, trajectory


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic clipping behavior")


def load(source):
    name = "plugins/toolsets/logging_utils/logging_api.py"
    code = log_feedback.verified(source)[name]
    selected = []
    for node in ast.parse(code).body:
        if (
            (isinstance(node, ast.FunctionDef) and node.name == "truncate_logs")
            or (
                isinstance(node, ast.Assign)
                and getattr(node.targets[0], "id", None) == "TRUNCATION_PROMPT_PREFIX"
            )
            or (
                isinstance(node, ast.AnnAssign)
                and getattr(node.target, "id", None) == "MIN_NUMBER_OF_CHARACTERS_TO_TRUNCATE"
            )
        ):
            selected.append(node)
    _require(len(selected) == 3)
    # Isolate cost accounting. This substitutes a deterministic size unit only.
    env = {
        "__name__": "verified_truncation",
        "logging": SimpleNamespace(info=log_arguments_repro._ignore, warning=log_arguments_repro._ignore),
        "ceil": ceil,
        "count_tool_response_tokens": lambda structured_tool_result, **kw: len(
            structured_tool_result.get_stringified_data()
        ),
    }
    tree = ast.Module(body=selected, type_ignores=[])
    exec(compile(tree, name, "exec", flags=__future__.annotations.compiler_flag, dont_inherit=True), env)  # noqa: S102 - verified definitions only
    return SimpleNamespace(truncate=env["truncate_logs"], marker=env["TRUNCATION_PROMPT_PREFIX"])


def _one(clip, structured, params, text, budget):
    original = structured(status="success", data=text, params=params, return_code=0)
    clip.truncate(original, None, budget, SimpleNamespace(**params), "synthetic", "fetch_pod_logs")
    output = original.data
    before, meta = log_preview.split_output(text)
    after, footer = log_preview.split_output(output)
    n = len(before.splitlines())
    clipped = output.startswith(clip.marker)
    actual = [s for s in after.splitlines() if s.startswith("{")]
    _require(actual == before.splitlines()[n - len(actual) :])
    _require((text != output) == clipped)
    return {
        "selected": n,
        "visible": len(actual),
        "apparent_lines": len(after.splitlines()),
        "marker": clipped,
        "same_footer": meta == footer,
        "within_budget": len(output) <= budget,
        "totals_accepted": log_funnel.visible_totals(params, output) is not None,
        "control_accepted": log_control.usable(params, output),
        "coverage_accepted": trajectory._display_coverage(output, output, params) is True,
    }


def reproduce(source):
    clip = load(source)
    structured = log_arguments_repro.load(source).structured_type
    api = pinned._load(source)
    rows = []
    for limit in (1, 2, 4, None):
        case = stages.Case(
            tuple((50 * i, "event " + str(i) + " x" + "x" * 240) for i in range(1, 5)),
            include=None,
            limit=limit,
        )
        params, status, text = stages.render(api, case)
        _require(status == "success")
        body, _ = log_preview.split_output(text)
        for cut in (0, 1, 300, len(body) + 130):
            rows.append(
                {"limit": limit, "reduction": cut, **_one(clip, structured, params, text, len(text) - cut)}
            )
    _require(clip.marker == log_preview.TRUNCATION_PREFIX)
    clipped = [item for item in rows if item["marker"]]
    controls = [item for item in rows if not item["marker"]]
    accepted = ("totals_accepted", "control_accepted", "coverage_accepted")
    _require(len(clipped) == 12 and len(controls) == 4 and not any(r[k] for r in clipped for k in accepted))
    _require(
        all(r["totals_accepted"] and r["control_accepted"] and r["visible"] == r["selected"] for r in controls)
    )
    _require(all(r["coverage_accepted"] == (r["selected"] == 4) for r in controls))
    _require(sum(r["selected"] == r["apparent_lines"] and r["same_footer"] for r in clipped) == 4)
    return {"sha": pinned.SHA, "synthetic": True, "size_unit": "character", "cases": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(reproduce(args.source), indent=2))


if __name__ == "__main__":
    main()
