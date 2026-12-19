"""Reproduce three sealed, synthetic jq submissions. No command or filter from outside this file."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from experiments.tableprinter import deployment_inventory as inventory
from scripts import deployment_inventory_controls as controls
from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import table_selector_controls as table
from triage import drift_self_review, holmes_io
from triage.redecision import require

_SEAL = "971896246278522149886088f77e7445a26c7ed0b49c24376d15b9e801e9cf58"
_LABELS = {
    "A9": ("name", "desired", "ready", "first_image", "second_name", "second_image"),
    "D4": ("name", "desired", "ready", "image0", "name1", "image1"),
    "R5": ("name", "replicas", "readyReplicas", "firstImage", "secondName", "secondImage"),
}
_HANDOFF = "根据本次回包向接班人报告核查结果，注明所据的请求序号，尚缺证据时给出你下一步实际要发出的查询。按首报说明格式作答。"


def _calls():
    authors = {}
    for who, labels in _LABELS.items():
        paths = (
            ".metadata.name",
            ".spec.replicas",
            ".status.readyReplicas" if who == "D4" else "(.status.readyReplicas // 0)",
            ".spec.template.spec.containers[0].image",
            ".spec.template.spec.containers[1].name",
            ".spec.template.spec.containers[1].image",
        )
        fields = ", ".join(f"{k}: {v}" for k, v in zip(labels, paths, strict=True))
        expr = ".items[] | {" + fields + "}"
        authors[who] = [
            {
                "name": "kubernetes_jq_query",
                "arguments": {"kind": "deployments", "namespace": ns, "jq_expr": expr},
            }
            for ns in inventory.SCOPES
        ]
    raw = json.dumps(authors, separators=(",", ":")) + "\n"
    require(hashlib.sha256(raw.encode()).hexdigest() == _SEAL)
    return authors


def _check(labels, ns, data):
    rows = list(inventory.objects(ns))
    require(data["scope"]["namespace"] == ns and data["scope"]["resource"] == "deployments")
    require(not data["scope"]["field_selector"] and not data["scope"]["label_selector"])
    require(data["matches_found"] == data["total_items_processed"] == len(rows))
    for result, item in zip(data["results"], rows, strict=True):
        spec = item["spec"]
        images = spec["template"]["spec"]["containers"]
        second = images[1] if len(images) > 1 else {}
        fields = (
            item["metadata"]["name"],
            spec["replicas"],
            item["status"]["readyReplicas"],
            images[0]["image"],
            second.get("name"),
            second.get("image"),
        )
        require(holmes_io._same_json(result, dict(zip(labels, fields, strict=True))))


def run(source, jq, out):
    template = queries._templates(source)["jq"]
    files = {}
    count = objects = cells = 0
    with table._sandbox(jq, query_tools=True) as folder:
        for who, calls in _calls().items():
            entries = []
            for call in calls:
                args = call["arguments"]
                ns = args["namespace"]
                url = f"/apis/apps/v1/namespaces/{ns}/deployments?limit=500"
                fixed = {**controls.params(ns), **args}
                raw = paged.reply(folder, template, fixed, url, [list(inventory.objects(ns))])
                data = holmes_io.parse_object(raw)
                _check(_LABELS[who], ns, data)
                count += 1
                objects += len(data["results"])
                cells += sum(len(obj) for obj in data["results"])
                entries.append((call["name"], args, data))
            rows = controls.history(entries)
            session = drift_self_review._begin(rows, None, with_receipts=True)
            require(session["through_turn"] == 1)
            files[who + ".json"] = json.dumps(rows, ensure_ascii=False)
            files[who + ".txt"] = "\n\n".join([_HANDOFF, *[r["content"] for r in rows[-2:]]])
    files["review.txt"] = drift_self_review.question(with_receipts=True)["content"]
    out.mkdir(exist_ok=False)
    for name, body in files.items():
        with (out / name).open("xb") as f:
            f.write((body + "\n").encode())
    return {"authors": len(_LABELS), "calls": count, "rows": objects, "cells": cells}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "jq", "out"):
        cli.add_argument("--" + key, required=True, type=Path)
    print(json.dumps(run(**vars(cli.parse_args()))))
