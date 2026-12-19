"""Retain named objects across synthetic pages, including a missing target label."""

import json
from contextlib import nullcontext

import pytest

from scripts import drift_metadata_controls as control


def _data(rows=None):
    return {
        "scope": {
            "namespace": "boutique",
            "resource": "endpointslices",
            "api_version": "discovery.k8s.io/v1",
            "field_selector": None,
            "label_selector": None,
        },
        "results": rows
        if rows is not None
        else [{"name": "edge-b", "value": "internal"}, {"name": "edge-a", "value": None}],
        "total_items_processed": 2,
        "matches_found": 2,
        "stderr": None,
        "notes": [],
    }


def test_identity_is_not_page_position():
    assert control._jq_values(_data()) == {"edge-a": None, "edge-b": "internal"}
    assert control._table_values({"rows": ["edge-b internal", "edge-a <none>"]}, "repaired") == {
        "edge-a": None,
        "edge-b": "internal",
    }


@pytest.mark.parametrize(
    "change",
    [
        "resource",
        "api_version",
        "namespace",
        "label_selector",
        "notes",
        "stderr",
        "matches_found",
        "total_items_processed",
        "duplicate",
        "extra",
        "missing",
        "type",
    ],
)
def test_refuse_unsupported_reply(change):
    data = _data()
    item = data["results"][0]
    if change in data["scope"]:
        data["scope"][change] = "other"
    elif change in data:
        data[change] = 3 if change.endswith(("processed", "found")) else "warning"
    elif change == "duplicate":
        item["name"] = "edge-a"
    elif change == "extra":
        item["third"] = 1
    elif change == "missing":
        item.pop("value")
    else:
        data["results"][0] = "edge-b"
    with pytest.raises(ValueError):
        control._jq_values(data)


@pytest.mark.parametrize(
    ("mode", "rows"),
    [
        ("repaired", ["edge-a frontend", "edge-b"]),
        ("dropped", ["edge-a frontend", "edge-b"]),
        ("repaired", ["edge-b internal", "edge-b frontend"]),
        ("dropped", ["edge-a"]),
        ("dropped", ["edge-c", "edge-a"]),
        ("original", ["edge-a frontend", "edge-b internal"]),
    ],
)
def test_reject_unrelated_table_rows(mode, rows):
    with pytest.raises(ValueError):
        control._table_values({"rows": rows}, mode)


def _table(_folder, _template, item):
    header, *rows = item["stdout"].splitlines()
    return {
        "header": header,
        "rows": rows,
        "count": len(rows),
        "notes": [],
        "stderr": None,
        "scope": {"namespace": "boutique", "field_selector": None, "label_selector": None},
    }


@pytest.mark.parametrize("change", ["swap", "false_presence", "false_absence", None])
def test_matrix_compares_all_named_values_even_on_reversed_pages(monkeypatch, tmp_path, change):
    layouts = []

    def reply(_folder, template, params, url, pages):
        assert template == "jq"
        assert params["namespace"] == "boutique" and params["kind"] == "endpointslices"
        assert (
            params["jq_expr"]
            == '.items[] | {name: .metadata.name, value: .metadata.labels["kubernetes.io/service-name"]}'
        )
        assert url == "/apis/discovery.k8s.io/v1/namespaces/boutique/endpointslices?limit=500"
        rows = [
            {
                "name": obj["metadata"]["name"],
                "value": obj["metadata"]["labels"].get("kubernetes.io/service-name"),
            }
            for page in pages
            for obj in page
        ]
        layouts.append((len(pages), rows[0]["name"]))
        if len(pages) == 2 and rows[0]["name"] == "edge-b":
            if change == "swap":
                rows[0]["value"], rows[1]["value"] = rows[1]["value"], rows[0]["value"]
            elif change == "false_presence":
                rows[1]["value"] = "frontend"
            elif change == "false_absence":
                rows[1]["value"] = None
        return json.dumps(_data(rows))

    monkeypatch.setattr(control.queries, "_templates", lambda path: {"jq": "jq"})
    monkeypatch.setattr(control.columns.table, "_template", lambda path: "table")
    monkeypatch.setattr(control.columns.table, "_sandbox", lambda jq, query_tools: nullcontext(tmp_path))
    monkeypatch.setattr(control.columns, "_reply", _table)
    monkeypatch.setattr(control.paged, "reply", reply)
    if change:
        with pytest.raises(ValueError):
            control.reproduce(tmp_path, tmp_path)
        return
    assert control.reproduce(tmp_path, tmp_path) == {
        "cases": 2,
        "printer_target_values": 1,
        "dropped_target_values": 0,
        "jq_target_values": 1,
        "jq_calls": 6,
        "jq_pages": 10,
        "jq_rows": 12,
    }
    assert layouts == [(1, "edge-a"), (2, "edge-a"), (2, "edge-b")] * 2
