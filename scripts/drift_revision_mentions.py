"""Locate literal revision mentions. Never infer controller ownership, adoption or causality."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter

from scripts import drift_followup, redecision
from scripts import drift_metadata_rows as rows
from triage import (
    cart_claim,
    decision_columns,
    decision_drift,
    decision_format,
    decision_review,
    endpoint_scope,
    holmes_io,
    tool_coach,
)
from triage.redecision import require

_CUE = re.compile(r"revision|发布版本|版本号|部署版本|修订号", re.IGNORECASE | re.ASCII)
_NUMBER = re.compile(
    r"(?<![a-zA-Z0-9_./-])(?:" + _CUE.pattern + r")[ \t]*(?:[:：=为][ \t]*)?"
    r"([1-9][0-9]{0,18})(?=[。！!）)\]】]|[,，、；;|](?![ \t]*[0-9])|\.?[ \t]*$)",
    _CUE.flags,
)
_TOKEN = re.compile(r"[a-zA-Z0-9_.-]+")
_INVALID = (TypeError, ValueError, KeyError, RecursionError)


def _fields(report):
    # Decode fields individually. A single serialized JSON line can span
    # several unrelated causes, objects, arbitrary keys and version values.
    for key in ("explanation", "unexplained"):
        yield key, report.get(key)
    for group, keys in (
        ("root_causes", ("object", "cause", "explains", "evidence")),
        ("not_causes", ("object", "why")),
    ):
        for i, row in enumerate(report.get(group, [])):
            for key in keys:
                yield f"{group}.{i}.{key}", row.get(key)
            if group == "root_causes" and isinstance(row.get("alternatives"), list):
                for j, item in enumerate(row["alternatives"]):
                    if isinstance(item, dict):
                        for key in ("why_not_ruled_out", "would_separate"):
                            yield f"{group}.{i}.alternatives.{j}.{key}", item.get(key)


def _lines(content, fmt, pending):
    if fmt["framing"] == "fenced" and fmt["final"] in {"complete", "nonfinal"}:
        text = content.strip()
        span = holmes_io.json_fence(text)
        require(span and span.blocks == 1)
        start = len(content) - len(content.lstrip())
        opening = start + text.rindex(chr(96) * 3, 0, span.body_start)
        end = start + span.end
        for part, offset, body in (("before", 0, content[:opening]), ("after", end, content[end:])):
            # Do not treat a previous JSON draft or another block as prose.
            if any(c in body for c in ("{", "}", chr(96) * 3, "~~~")):
                continue
            first = len(content[:offset].splitlines()) if offset else 1
            for n, line in enumerate(body.splitlines(), first):
                yield part, n, line
    if fmt["scope_supported"]:
        report = cart_claim._report(pending)
        require(report is not None)
        for path, value in _fields(report):
            multiple = path == "unexplained" or path.endswith(".evidence")
            if multiple and type(value) is not list:
                continue
            for i, v in enumerate(value if multiple else [value]):
                if isinstance(v, str):
                    for n, line in enumerate(v.splitlines(), 1):
                        yield f"{path}.{i}" if multiple else path, n, line


def _pod_table(read):
    data = rows._body(read, "table", resource="pods")
    columns = read.args["columns"]
    require(decision_columns._projection(columns) == [])
    paths = [col.partition(":")[2] for col in columns.split(",")]
    require(paths[0] == rows._NAME and paths.count(rows._NAME) == 1)
    found = set()
    for line in data["rows"]:
        require(re.fullmatch(r"[ -~\t]+", line))
        cells = line.split()
        require(len(cells) == len(paths))
        name = endpoint_scope._name(cells[0])
        require(name not in found)
        found.add(name)
    return found, any(
        p == ".metadata" or re.match(r"\.metadata\.ownerReferences(?:$|\.|\[)", p) for p in paths
    )


def _tables(history, archive, reads, namespace):
    tables = {}
    for issued, read in reads.items():
        if (
            not read
            or read.name != decision_columns._TOOL
            or read.args.get("kind") != "pods"
            or read.args.get("namespace") != namespace
        ):
            continue
        try:
            tables[issued] = _pod_table(read)
        except _INVALID:
            continue
    if tables:
        drift_followup.bind(history, archive, {"rows": []}, additional=tables)
    return tables


def _mentions(lines, known, revisions, tables):
    for field, number, line in lines:
        cues = list(_CUE.finditer(line))
        if not cues:
            continue
        # Never treat a longer resource name as the name of its controller.
        matches = []
        version = _NUMBER.search(line)
        for word in _TOKEN.finditer(line.rstrip().removesuffix(".")):
            if version and word.start() < version.end() and version.start() < word.end():
                continue
            token = word[0]
            if token in known:
                matches.append((token, token))
            elif (prefix := token.rpartition("-")[0]) in known:
                matches.append((token, prefix))
        if not any(key in revisions for _, key in matches):
            continue
        item = {"field": field, "line": number}
        if len(matches) != 1 or len(cues) != 1 or not version:
            yield {**item, "kind": "ambiguous"}
            continue
        ((name, key),) = matches
        if name != key:
            listed = [n for n, (pods, _) in tables.items() if name in pods]
            yield {
                **item,
                "kind": "longer_name",
                "pod_tables": sorted(listed),
                "same_digits": version[1] == revisions[key],
            }
        else:
            yield {**item, "kind": "same_digits" if version[1] == revisions[key] else "other_digits"}


def audit(history, archive):
    decision_drift._prefix(history, False)
    pending = decision_review._unsigned_message(history[-1])
    fmt = decision_format.inspect(pending)
    require(fmt)
    content = pending["content"]
    lines = list(_lines(content, fmt, pending))
    result = {
        "final": fmt["final"],
        "framing": fmt["framing"],
        "readable_single": fmt["scope_supported"],
        "cue_anywhere": bool(_CUE.search(content)) or any(_CUE.search(line) for _, _, line in lines),
        "cue_in_fields": any(k not in ("before", "after") and _CUE.search(line) for k, _, line in lines),
        "pages": [],
    }
    origins = rows.audit(history, archive)
    if not origins:
        return result
    reads = {
        pos["issued"]: drift_followup._read(pos, req, reply)
        for pos, req, reply in tool_coach._arrivals(history, latest_only=False)
    }
    by_namespace = {}
    for row in origins:
        for page in row.get("pages", []):
            if page["state"] != "compared" or not page["with_revision"]:
                continue
            read = reads[row["issued"]]
            known = rows._visible(read)
            _, _, values = rows._revisions(reads[page["issued"]])
            current = {k: v for k, (t, v) in values.items() if known.get(k) == t and v is not None}
            require(len(current) == page["with_revision"])
            namespace = read.args["namespace"]
            if namespace not in by_namespace:
                by_namespace[namespace] = _tables(history, archive, reads, namespace)
            tables = by_namespace[namespace]
            result["pages"].append(
                {
                    "origin": row["issued"],
                    "issued": page["issued"],
                    "phase": page["phase"],
                    "with_revision": len(current),
                    "pod_tables": [
                        {"issued": n, "owner_path": owner} for n, (_, owner) in sorted(tables.items())
                    ],
                    "mentions": list(_mentions(lines, known.keys() | values.keys(), current, tables)),
                }
            )
    return result


def collect():
    counts = Counter()
    records = {}
    for label, h, a in redecision.histories():
        item = audit(h, a)
        records[label] = item
        counts.update(runs=1, pages=len(item["pages"]))
        for key in ("cue_anywhere", "readable_single", "cue_in_fields"):
            counts[key] += int(item[key])
        for page in item["pages"]:
            for hit in page["mentions"]:
                field = hit["field"] if hit["field"] in {"before", "after"} else "field"
                counts[field + "_" + hit["kind"] + "_page_lines"] += 1
    return {"counts": counts, "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - do not report raw exceptions
        sys.exit("Could not verify revision mentions.")
