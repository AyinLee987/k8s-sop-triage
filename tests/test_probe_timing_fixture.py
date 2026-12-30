"""Test-only timing fixture never changes the baseline service or the V4 answer book."""

from pathlib import Path

import pytest
import yaml

from experiments.business import probe_timing_entry as entry
from experiments.business import probe_timing_fixture as f
from triage.lifecycle import load_boutique_v4


def test_targets_and_gate_shape():
    items = [
        v
        for v in yaml.safe_load_all(
            Path("boutique/kubernetes-manifests-v0.10.3.yaml").read_text("utf8")
        )
        if v
    ]
    ports = {}
    for v in items:
        v["metadata"]["namespace"] = "boutique"
        if v["kind"] == "Deployment":
            c = v["spec"]["template"]["spec"]["containers"][0]
            if proto := c.get("livenessProbe", {}).get("grpc"):
                ports[v["metadata"]["name"]] = proto["port"]
    assert ports == f.PORTS
    obj = f.install(items)
    assert obj["kind"] == "ConfigMap" and obj["immutable"]
    compile(obj["data"]["entry.py"], "entry.py", "exec")
    with pytest.raises(ValueError):
        f.install(items)
    orig = next(r for r in load_boutique_v4() if r["id"] == "FL08")
    for case in ("H01", "H04"):
        assert f.shape(orig, case) == orig
    for case in ("H02", "H03"):
        alt = f.shape(orig, case)
        assert alt["inject"] == orig["inject"][:7] and len(orig["inject"]) == 10
        assert alt["confirm"]["checks"] == orig["confirm"]["checks"][:1]
        assert alt["reset"] == orig["reset"] and alt["answer"] == orig["answer"]
    with pytest.raises(ValueError):
        f.shape(orig, "other")


def test_two_independent_counters_and_expiry(tmp_path):
    x = entry.Fixture(tmp_path)
    assert x.schedule("health", 0) == (0, 0)
    (tmp_path / "until").write_text("3000")
    assert x.schedule("health", 0) == (0, 0)
    for i in range(1, 18):
        assert x.schedule("business", 400) == (i, 590 if i != 17 else 1100)
    assert x.schedule("health", 400) == (1, 590)
    assert x.schedule("health", 3000) == (0, 0)


def test_control_yields_an_actual_receipt_on_handler_failure(tmp_path):
    import json

    x = entry.Fixture(tmp_path)

    class Context:
        def is_active(self):
            return False

    def fail(request, context):
        raise ValueError("fixture")

    with pytest.raises(ValueError):
        x.serve("health", fail, None, Context())
    row = json.loads((tmp_path / "events").read_text())
    assert row[:3] == ["health", 0, 0] and row[-2:] == [False, False]
