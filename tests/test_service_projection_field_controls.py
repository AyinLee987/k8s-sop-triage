"""Synthetic jq-shaped replies only. Never run a subprocess in these tests."""

import json
import subprocess
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from scripts import service_field_controls as fields


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected subprocess"))


def _project(item, code):
    metadata, spec = item["metadata"], item["spec"]
    row = {"name": metadata["name"]}
    assert item["kind"] == "Service" and item["apiVersion"] == "v1"
    if "sel:" in code:
        row["sel"] = metadata["labels"] if "sel:.metadata.labels" in code else spec["selector"]
    else:
        row["selector"] = spec["selector"]
    if "managedFields:" in code:
        row.update(resourceVersion=metadata["resourceVersion"], managedFields=[])
        for entry in metadata["managedFields"]:
            public = {k: entry[k] for k in ("manager", "operation", "time")}
            keys = sorted(entry["fieldsV1"])
            if "map(select(" in code:
                assert keys == ["f:metadata", "f:spec"]
                keys = [key for key in keys if key == "f:spec"]
            row["managedFields"].append(dict(public, fieldsV1=keys))
        return row
    ports = []
    for source in spec["ports"]:
        p = dict(source)
        if "port:.targetPort" in code:
            p["port"], p["targetPort"] = p["targetPort"], p["port"]
        if "target:" in code:
            p = {"port": p["port"], "target": p["targetPort"]}
        if "type:" in code:
            p = {k: p[k] for k in ("port", "targetPort", "protocol")}
        ports.append(p)
    row["ports" if "ports:" in code else "port"] = ports
    if "type:" in code:
        assert spec["type"] == "ClusterIP"
        row["type"] = item.get("status", {}).get("type") if "type:.status" in code else item.get("type")
    return row


def _render(rows):
    return "".join(json.dumps(row) + "\n" for row in rows).encode()


def _run(code, payload):
    service_list = json.loads(payload)
    assert service_list["kind"] == "ServiceList" and service_list["apiVersion"] == "v1"
    rows = [_project(item, code) for item in service_list["items"]]
    output = _render([rows] if code.startswith("[") else rows)
    return SimpleNamespace(returncode=0, stderr=b"", stdout=output)


def test_each_fixed_projection_and_wrong_source_share_the_exact_output_in_both_orders_and_forms():
    seen = {}

    def record(code, payload):
        order = tuple(item["metadata"]["name"] for item in json.loads(payload)["items"])
        result = _run(code, payload)
        assert (code, order) not in seen
        seen[code, order] = result.stdout
        return result

    report = fields.experiment(record)
    assert report["version"] == 1 and report["synthetic"] is True and report["jq_version"] == "jq-1.8.1"
    assert report["cases"] == 4 and report["orders"] == report["forms"] == 2
    assert set(report["by_case"]) == {"aliases", "whole", "unused", "management"}
    assert report["counts"] == {
        "runs": 36,
        "verified": 16,
        "abstained": 20,
        "identical_controls": 20,
        "services": 48,
        "selector_changed": 32,
        "ports_partial": 16,
        "ports_different": 12,
        "ports_matches": 8,
        "ports_not_projected": 12,
    }
    names = ("shippingservice", "paymentservice", "frontend-external")
    for label, variants in fields._PROGRAMS.items():
        totals = report["by_case"][label]
        assert totals["verified"] == 4 and totals["selector_changed"] == 8
        assert totals["abstained"] == totals["identical_controls"] == (8 if label == "aliases" else 4)
        for order in (names, names[::-1]):
            for wrapped in (False, True):
                codes = ["[" + s + "]" if wrapped else s for s in variants.values()]
                assert len({seen.pop((code, order)) for code in codes}) == 1
    assert not seen
    text = json.dumps(report)
    for private in (*names, "synthetic-owner", "resourceVersion", "f:spec", ".items", ".metadata", "50051"):
        assert private not in text


def test_forged_projections_change_the_underlying_evidence():
    original = fields._items("direct")
    labels = fields._items("labels")
    swapped = fields._items("swapped")
    filtered = fields._items("filtered")
    for true, false, reverse, extra in zip(original, labels, swapped, filtered, strict=True):
        assert false["metadata"]["labels"] == true["spec"]["selector"]
        assert false["spec"]["selector"] == true["metadata"]["labels"]
        left, right = true["spec"]["ports"][0], reverse["spec"]["ports"][0]
        assert (left["port"], left["targetPort"]) == (right["targetPort"], right["port"])
        assert set(true["metadata"]["managedFields"][0]["fieldsV1"]) == {"f:spec"}
        assert set(extra["metadata"]["managedFields"][0]["fieldsV1"]) == {"f:metadata", "f:spec"}
    assert original[0]["spec"]["selector"] != labels[0]["spec"]["selector"]
    assert original[0]["spec"]["ports"] != swapped[0]["spec"]["ports"]
    assert fields._items("other_null") == original


@pytest.mark.parametrize("damage", ["exit", "warning", "shape", "order", "number", "duplicate", "format"])
def test_bad_process_or_unexpected_output_cannot_pass_the_controls(damage):
    def run(code, payload):
        result = _run(code, payload)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        if damage == "exit":
            result.returncode = 1
        elif damage == "warning":
            result.stderr = b"unexpected warning"
        elif damage == "shape":
            result.stdout = _render([rows])
        elif damage == "order":
            result.stdout = _render(rows[::-1])
        elif damage == "number":
            rows[0]["ports"][0]["target"] = float(rows[0]["ports"][0]["target"])
            result.stdout = _render(rows)
        elif damage == "duplicate":
            result.stdout = result.stdout.replace(b'{"name":', b'{"name":"duplicate","name":', 1)
        elif damage == "format" and ".metadata.labels" in code:
            result.stdout = b" " + result.stdout
        return result

    with pytest.raises(ValueError):
        fields.experiment(run)


@pytest.mark.parametrize("damage", ["accept_forgery", "reason", "port", "owner", "baseline"])
def test_oracle_checks_provenance_and_the_exact_per_service_conclusions(monkeypatch, damage):
    original = fields.service_field_review.assess

    def assess(params, data):
        if damage == "accept_forgery":
            expression = params["jq_expr"].replace("sel:.metadata.labels", "sel:.spec.selector")
            params = dict(params, jq_expr=expression)
        state, view, reasons = original(params, data)
        if view:
            external, payment, shipping = view["items"]
            if damage == "reason":
                reasons = []
            elif damage == "port":
                external["ports"], shipping["ports"] = shipping["ports"], external["ports"]
            elif damage == "owner":
                payment["selected_app"] = shipping["selected_app"]
            elif damage == "baseline":
                state = "checked"
        return state, view, reasons

    monkeypatch.setattr(fields.service_field_review, "assess", assess)
    with pytest.raises(ValueError):
        fields.experiment(_run)


def test_cli_only_uses_verified_runner_and_writes_a_new_count_report(tmp_path, monkeypatch, capsys):
    opened = []

    @contextmanager
    def verified(path):
        opened.append(path)
        yield _run

    monkeypatch.setattr(fields.controls, "_verified_jq", verified)
    jq, out = tmp_path / "fake", tmp_path / "out.json"
    args = ["--jq", str(jq), "--out", str(out)]
    assert fields.main(args) == 0
    expected = fields.experiment(_run)
    content = (json.dumps(expected, indent=2, sort_keys=True) + "\n").encode()
    assert out.read_bytes() == content
    assert json.loads(capsys.readouterr().out) == expected["counts"]
    with pytest.raises(SystemExit) as exc:
        fields.main(args)
    assert exc.value.code == 2 and opened == [jq] and out.read_bytes() == content


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_same_size_unverified_binary_never_runs(tmp_path, monkeypatch, capsys, platform):
    monkeypatch.setattr(fields.controls.sys, "platform", platform)
    filename, size, _ = fields.controls._ASSETS[platform]
    jq, out = tmp_path / filename, tmp_path / "out.json"
    jq.write_bytes(b"x" * size)
    with pytest.raises(SystemExit) as exc:
        fields.main(["--jq", str(jq), "--out", str(out)])
    streams = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists() and not streams.out and filename not in streams.err


def test_runner_failure_does_not_disclose_raw_text_or_publish_partial_data(tmp_path, monkeypatch, capsys):
    @contextmanager
    def verified(path):
        def fail(*args):
            raise ValueError("private diagnostic")

        yield fail

    monkeypatch.setattr(fields.controls, "_verified_jq", verified)
    out = tmp_path / "out.json"
    with pytest.raises(SystemExit) as exc:
        fields.main(["--jq", "ignored", "--out", str(out)])
    streams = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists() and not streams.out
    assert "private diagnostic" not in streams.err
