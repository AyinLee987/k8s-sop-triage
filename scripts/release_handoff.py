"""Synthetic handoff probes. Reproduce fixed literals only, never a submission or an archived expression."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from experiments.tableprinter import revision_columns, service_pairs
from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import release_goal_controls as lab
from scripts import table_column_controls as tables
from triage import holmes_io, query_review, release_goal
from triage.redecision import require

_FIRST = "d4394aead5e912183c6ccccce7c7186d986c21a42b2950b88de6e3984ff8161d"
_JQ = (
    '.items[] | {name: .metadata.name, revision: .metadata.annotations["deployment.kubernetes.io/revision"]}'
)
_IMG = "NAME:.metadata.name,IMAGE:.spec.template.spec.containers[0].image"
_REV = r"NAME:.metadata.name,REVISION:.metadata.annotations.deployment\.kubernetes\.io/revision"
_UNESCAPED = _REV.replace("\\", "")
_SCOPE = {"kind": "replicasets", "namespace": "boutique"}
_SECOND = "015e5731a6ed588de1cafcce90c31dfdce94aad8ca734fb8b9f8d03f9649489a"
_JQ_IMAGE = ".items[] | {name: .metadata.name, image: .spec.template.spec.containers[0].image}"


def _sealed():
    jq = {"name": "kubernetes_jq_query", "arguments": {**_SCOPE, "jq_expr": _JQ}}

    def table(columns):
        return {"name": "kubernetes_tabular_query", "arguments": {**_SCOPE, "columns": columns}}

    requests = [jq, table(_IMG), table(_REV)]
    raw = (json.dumps(requests, separators=(",", ":")) + "\n").encode()
    require(hashlib.sha256(raw).hexdigest() == _FIRST)
    return requests


def _later():
    second = [{"name": "kubernetes_jq_query", "arguments": {**_SCOPE, "jq_expr": _JQ_IMAGE}}, _sealed()[2]]
    raw = (json.dumps(second, separators=(",", ":")) + "\n").encode()
    require(hashlib.sha256(raw).hexdigest() == _SECOND)
    return second


def _print(server, invoke):
    _sealed()
    out = []
    for change in (None, *lab._GOALS):
        rows = [(item, None) for item in lab._objects(change)]
        with patch.object(revision_columns.controls, "_fixtures", return_value=rows):
            for columns in (_IMG, _REV, _UNESCAPED):
                server.reads = 0
                child = invoke("get", "replicasets", "-n", "boutique", "-o", "custom-columns=" + columns)
                require(not child.returncode and not child.stderr and server.reads == 1 and not server.errors)
                out.append(child.stdout)
    return out


def capture(path):
    data = service_pairs._isolated(_print, handler=revision_columns._ReplicaSets)
    with path.open("xb") as file:
        file.write(json.dumps(data).encode())
    return {"captures": len(data)}


def _check(job, required):
    initial = [{"role": "user", "content": "Release check"}]
    finish = release_goal.begin(initial, namespace="boutique", required=required, compacted=False)
    fn = {"name": job["name"], "arguments": json.dumps(job["arguments"])}
    draft = {"role": "assistant", "tool_calls": [{"type": "function", "id": "handoff", "function": fn}]}
    return finish([*initial, draft], compacted=False)["state"]


def replay(source, jq, path):
    first, second = _sealed(), _later()
    raw = holmes_io.parse_json(path.read_text(encoding="utf8"))
    require(isinstance(raw, list) and len(raw) == 9)
    template = queries._templates(source)
    captures = []
    with tables.table._sandbox(jq, query_tools=True) as folder:
        for i, change in enumerate((None, *lab._GOALS)):
            args = {**lab.fixtures._SCOPE, "jq_expr": _JQ}
            output = paged.reply(folder, template["jq"], args, lab.fixtures._URL, [lab._objects(change)])
            direct = holmes_io.parse_object(output)
            require(query_review._classify("jq", args, direct) == "nonempty")
            records = direct["results"]
            rev = [["cart-blue", "18" if change == "revision" else "17"], ["cart-green", "19"]]
            images = [
                ["cart-blue", "demo:v9" if change == "first_image" else "demo:v0"],
                ["cart-green", "demo:v1"],
            ]
            require(records == [{"name": n, "revision": v} for n, v in rev])
            replies = [direct]
            for j, columns in enumerate((_IMG, _REV, _UNESCAPED)):
                item = {**_SCOPE, "columns": columns, "stdout": raw[i * 3 + j], "stderr": ""}
                response = tables._reply(folder, template["table"], item)
                require(query_review._classify("table", tables._params(item), response) == "nonempty")
                expected = (images, rev, [[name, "<none>"] for name, _ in rev])[j]
                require([r.split() for r in response["rows"]] == expected)
                replies.append(response)
            image_args = {**args, "jq_expr": _JQ_IMAGE}
            body = paged.reply(folder, template["jq"], image_args, lab.fixtures._URL, [lab._objects(change)])
            image_data = holmes_io.parse_object(body)
            require(query_review._classify("jq", image_args, image_data) == "nonempty")
            require(image_data["results"] == [{"name": name, "image": value} for name, value in images])
            captures.append([*replies, image_data])
    for i, target in enumerate(("revision", "first_image", "revision", None, "first_image")):
        require((captures[0][i] != captures[1][i]) == (target == "revision"))
        require((captures[0][i] != captures[2][i]) == (target == "first_image"))
    states = [_check(req, g) for req, g in zip(first, ("revision", "first_image", "revision"), strict=True)]
    later = [_check(req, g) for req, g in zip(second, ("first_image", "revision"), strict=True)]
    return {"states": states, "later": later, "first": captures[0][:3], "receipts": 15}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--capture", type=Path, required=True)
    cli.add_argument("--source", type=Path)
    cli.add_argument("--jq", type=Path)
    opt = cli.parse_args()
    require((opt.source is None) == (opt.jq is None))
    result = capture(opt.capture) if opt.source is None else replay(opt.source, opt.jq, opt.capture)
    print(json.dumps(result, sort_keys=True))
