"""Fixed Deployment inventory controls using a verified Holmes checkout, jq and canned tables."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.tableprinter import deployment_inventory as inventory
from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import table_selector_controls as table
from triage import drift_prompt, holmes_io, tool_evidence
from triage.redecision import require

JQ = """.items[] | {name: .metadata.name, want: .spec.replicas, ready: .status.readyReplicas,
app: .spec.template.spec.containers[0].image, proxy: .spec.template.spec.containers[1].name,
img: .spec.template.spec.containers[1].image}"""
SHELL = r"""
kubectl() {
    printf '%s\0' "$@" >> invoked
    if [ "$1" = api-resources ]; then echo nodes; return 0; fi
    if [ "$1" != get ]; then return 2; fi
    cat output
    cat diagnostic >&2
    return "$EXIT_CODE"
}
"""


def params(namespace):
    require(namespace in inventory.SCOPES)
    return {"namespace": namespace, "kind": "deployments", "field_selector": None, "label_selector": None}


def jq_reply(folder, template, fixed, changed=False):
    ns = fixed["namespace"]
    require(fixed == {**params(ns), "jq_expr": JQ})
    url = f"/apis/apps/v1/namespaces/{ns}/deployments?limit=500"
    rows = list(inventory.objects(ns, changed))
    output = paged.reply(folder, template, fixed, url, [rows])
    data = holmes_io.parse_object(output)
    require(data["scope"]["namespace"] == ns and data["scope"]["resource"] == "deployments")
    return data


def table_reply(folder, template, namespace, key, page):
    # Capture data is read only as stdin-equivalent bytes, never a command or template.
    columns = inventory.COLUMNS[key]
    args = {**params(namespace), "columns": columns, "filter_pattern": None}
    args['namespace if namespace is string else ""'] = args.pop("namespace")
    require(
        page.keys() == {"code", "stdout", "stderr"} and type(page["code"]) is int and page["code"] in (0, 1)
    )
    argv = [
        "api-resources",
        "--namespaced=false",
        "-o",
        "name",
        "get",
        "deployments",
        "-n",
        namespace,
        "-o",
        "custom-columns=" + columns,
    ]
    with TemporaryDirectory(dir=folder) as cwd:
        root = Path(cwd)
        (root / "output").write_text(page["stdout"], encoding="utf8")
        (root / "diagnostic").write_text(page["stderr"], encoding="utf8")
        result = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-s"],
            input=(SHELL + table._substitute(template, args)).encode(),
            cwd=cwd,
            timeout=6,
            check=True,
            env={
                "PATH": str(folder),
                "HOME": cwd,
                "LANG": "C",
                "TMPDIR": cwd,
                "EXIT_CODE": str(page["code"]),
            },
            capture_output=True,
        )
        require(
            not result.stderr
            and (root / "invoked").read_bytes() == b"".join(v.encode() + b"\0" for v in argv)
        )
    data = holmes_io.parse_object(result.stdout)
    require(
        not data["notes"] and data["scope"] == {k: v for k, v in params(namespace).items() if k != "kind"}
    )
    return data


def history(entries, *, offset=0):
    """Original batch issue order, reverse arrival. No model-generated argument is evaluated."""
    requests, replies = [], []
    for i, (name, args, data) in enumerate(entries, 1):
        call_id = f"inventory-{offset + i}"
        fn = {"name": name, "arguments": json.dumps(args)}
        requests.append({"type": "function", "id": call_id, "function": fn})
        meta = {"tool_name": name, "tool_call_id": call_id}
        content = (
            tool_evidence._ECHO
            + fn["arguments"]
            + tool_evidence._END
            + tool_evidence._META
            + json.dumps(meta)
            + "\n"
            + json.dumps(data)
        )
        replies.append({"role": "tool", "name": name, "tool_call_id": call_id, "content": content})
    return [
        {"role": "user", "content": inventory.QUESTION},
        {"role": "assistant", "tool_calls": requests},
        *reversed(replies),
    ]


def check_control(ns, key, pages):
    east = ns == inventory.EAST
    fails = east and key in ("image", "name_first", "image_first")
    if fails:
        require(
            all(
                v["stderr"] == inventory.ERROR and v["count"] == 0 and not v["rows"] and v["header"] is None
                for v in pages
            )
        )
    else:
        require(all(not v["stderr"] and v["count"] == len(v["rows"]) == 3 for v in pages))
    visible = pages[0] != pages[1]
    require(visible == (not fails and key != "first"))
    args = {**params(ns), "columns": inventory.COLUMNS[key], "filter_pattern": None}
    rows = history([("kubernetes_tabular_query", args, pages[0])])
    actions = drift_prompt.verified_batch(rows, compacted=False)["actions"]
    require(all(v["kind"] == "container_index" and v["verified_by"] == "reply" for v in actions))
    require(not actions or fails)
    return {"index_error": fails, "change_visible": visible, "located": bool(actions)}


def run(source, jq, capture):
    templates = queries._templates(source)
    raw = holmes_io.parse_object(capture.read_bytes())
    require(raw.keys() == set(inventory.SCOPES))
    report = {}
    with table._sandbox(jq, query_tools=True) as folder:
        for ns, raw_pages in raw.items():
            require(raw_pages.keys() == inventory.COLUMNS.keys())
            report[ns] = {}
            for key, tables in raw_pages.items():
                require(len(tables) == 2)
                pages = [table_reply(folder, templates["table"], ns, key, page) for page in tables]
                report[ns][key] = check_control(ns, key, pages)
            fixed = {**params(ns), "jq_expr": JQ}
            for changed in (False, True):
                data = jq_reply(folder, templates["jq"], fixed, changed)
                got = {v["name"]: v for v in data["results"]}
                require(got.keys() == {"checkout", "ledger", "web"})
                require(got["checkout"]["img"] == ("store/audit:8" if changed else "store/audit:7"))
                require(got["ledger"]["proxy"] == (None if ns == inventory.EAST else "audit"))
                require(got["ledger"]["img"] == (None if ns == inventory.EAST else "store/audit:7"))
                require(got["web"]["img"] == ("store/audit:6" if ns == inventory.EAST else "store/audit:7"))
            report[ns]["jq"] = {"change_visible": True, "rows": 3}
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "jq", "capture"):
        cli.add_argument("--" + name, type=Path, required=True)
    options = cli.parse_args()
    print(json.dumps(run(**vars(options)), sort_keys=True))
