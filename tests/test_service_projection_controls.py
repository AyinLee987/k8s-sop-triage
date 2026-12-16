"""Synthetic Service controls with a fake runner. No executable or historical input is needed."""

import json
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts import service_projection_controls as controls


def _fake_run(code, payload):
    direct, forced = controls._DIRECT, controls._FORCED
    assert code in (direct, forced, "[" + direct + "]", "[" + forced + "]")
    source = json.loads(payload)
    assert source["kind"] == "ServiceList" and source["apiVersion"] == "v1"
    rows = []
    for item in source["items"]:
        assert item["kind"] == "Service" and item["apiVersion"] == "v1"
        name, spec = item["metadata"]["name"], item["spec"]
        selector = spec["selector"]
        if forced in code:
            if name == "shippingservice":
                selector = {"app": "paymentservice"}
            elif name == "paymentservice":
                selector = {"app": "shippingservice"}
        rows.append({"name": name, "selector": selector, "ports": spec["ports"]})
    output = "".join(json.dumps(row) + "\n" for row in ([rows] if code.startswith("[") else rows))
    return SimpleNamespace(returncode=0, stdout=output.encode(), stderr=b"")


def test_swap_changes_only_the_pairing_and_port_control_only_the_target():
    cases = {label: items for label, _, items, _ in controls._cases()}
    base = cases["aligned"]
    assert cases["forced_selector"] == base
    swapped = deepcopy(base)
    shipping, payment, external = swapped
    assert [item["metadata"]["name"] for item in swapped] == [
        "shippingservice",
        "paymentservice",
        "frontend-external",
    ]
    assert external["spec"]["selector"] == {"app": "frontend"}
    a, b = shipping["spec"], payment["spec"]
    assert a["ports"] == b["ports"]
    assert a["selector"] == {"app": "shippingservice"} and b["selector"] == {"app": "paymentservice"}
    a["selector"], b["selector"] = b["selector"], a["selector"]
    assert cases["swapped"] == swapped
    different = deepcopy(base)
    different[0]["spec"]["ports"][0]["targetPort"] += 1
    assert cases["port_only"] == different


def test_forms_and_orders_include_identical_real_and_forged_results():
    observed = {}

    def run(code, payload):
        result = _fake_run(code, payload)
        items = json.loads(payload)["items"]
        order = tuple(row["metadata"]["name"] for row in items)
        shipping = next(row["spec"] for row in items if row["metadata"]["name"] == "shippingservice")
        if controls._FORCED in code:
            arm = "forced_selector"
        elif shipping["selector"]["app"] == "paymentservice":
            arm = "swapped"
        elif shipping["ports"][0]["targetPort"] == 50052:
            arm = "port_only"
        else:
            arm = "aligned"
        key = (arm, order, code.startswith("["))
        assert key not in observed
        observed[key] = result.stdout
        return result

    report = controls.experiment(run)
    assert len(observed) == 16
    order = ("shippingservice", "paymentservice", "frontend-external")
    for names in (order, order[::-1]):
        for wrapped in (False, True):
            assert observed["swapped", names, wrapped] == observed["forced_selector", names, wrapped]
            assert observed["aligned", names, wrapped] != observed["swapped", names, wrapped]
    checked = {
        "runs": 4,
        "verified": 4,
        "abstained": 0,
        "services": 12,
        "selector_changed": 0,
        "port_changed": 0,
    }
    assert report == {
        "version": 1,
        "orders": 2,
        "forms": 2,
        "cases": 4,
        "counts": {
            "runs": 16,
            "verified": 12,
            "abstained": 4,
            "services": 36,
            "selector_changed": 8,
            "port_changed": 4,
        },
        "by_case": {
            "aligned": checked,
            "swapped": dict(checked, selector_changed=8),
            "port_only": dict(checked, port_changed=4),
            "forced_selector": dict(checked, verified=0, abstained=4, services=0),
        },
    }


@pytest.mark.parametrize(
    "damage", ["exit", "warning", "partial", "alias", "reverse", "group", "selector", "port", "duplicate"]
)
def test_bad_process_or_changed_projection_is_rejected(damage):
    def run(code, payload):
        process = _fake_run(code, payload)
        rows = [json.loads(line) for line in process.stdout.splitlines()]
        if damage == "exit":
            process.returncode = 1
        elif damage == "warning":
            process.stderr = b"warning"
        elif damage == "partial":
            rows.pop()
        elif damage == "alias":
            rows[0]["alias"] = rows[0].pop("name")
        elif damage == "reverse":
            rows.reverse()
        elif damage == "group":
            rows = [rows]
        elif damage == "selector":
            rows[0]["selector"], rows[1]["selector"] = rows[1]["selector"], rows[0]["selector"]
        elif damage == "port":
            rows[0]["ports"][0]["targetPort"] = 50051.0
        elif damage == "duplicate":
            process.stdout = process.stdout.replace(b'{"name":', b'{"name":"other", "name":', 1)
            return process
        process.stdout = "".join(json.dumps(r) + "\n" for r in rows).encode()
        return process

    with pytest.raises(ValueError):
        controls.experiment(run)


@pytest.mark.parametrize("damage", ["trust_forgery", "wrong_pair", "wrong_port_owner", "false_positive"])
def test_oracle_verifies_each_service_and_abstention(monkeypatch, damage):
    summarize = controls.service_projection.summarize

    def wrong(params, data):
        if damage == "trust_forgery":
            params = dict(params, jq_expr=params["jq_expr"].replace(controls._FORCED, controls._DIRECT))
        view = summarize(params, data)
        if view is not None:
            external, payment, shipping = view["items"]
            if damage == "wrong_pair" and shipping["changed"]:
                shipping["selected_app"], payment["selected_app"] = (
                    payment["selected_app"],
                    shipping["selected_app"],
                )
            elif damage == "wrong_port_owner":
                shipping["ports"], payment["ports"] = payment["ports"], shipping["ports"]
            elif damage == "false_positive":
                external["changed"] = True
        return view

    monkeypatch.setattr(controls.service_projection, "summarize", wrong)
    with pytest.raises(ValueError):
        controls.experiment(_fake_run)


def test_cli_uses_verified_runner_and_exclusive_output(monkeypatch, tmp_path, capsys):
    opened = []

    @contextmanager
    def verified(path):
        opened.append(path)
        yield _fake_run

    monkeypatch.setattr(controls.controls, "_verified_jq", verified)
    jq, out = tmp_path / "fake", tmp_path / "new.json"
    args = ["--jq", str(jq), "--out", str(out)]
    assert controls.main(args) == 0
    report = controls.experiment(_fake_run)
    assert json.loads(out.read_text(encoding="utf8")) == report
    assert json.loads(capsys.readouterr().out) == report["counts"]
    with pytest.raises(SystemExit) as error:
        controls.main(args)
    assert error.value.code == 2 and opened == [jq]
    assert json.loads(out.read_text(encoding="utf8")) == report


def test_failure_cannot_publish_raw_diagnostics_or_partial_counts(monkeypatch, tmp_path, capsys):
    @contextmanager
    def verified(_path):
        def fail(*_args):
            raise ValueError("private fixture text")

        yield fail

    monkeypatch.setattr(controls.controls, "_verified_jq", verified)
    out = tmp_path / "new.json"
    with pytest.raises(SystemExit) as error:
        controls.main(["--jq", "fake", "--out", str(out)])
    assert error.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert not captured.out and "private fixture text" not in captured.err
