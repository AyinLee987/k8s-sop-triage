import json

import pytest

from scripts import cap_shortcut as s


def test_select_server_not_sidecar_and_include_ties():
    old = {
        "a": {"server": 200},
        "b": {"server": 200},
        "c": {"other": 20},
        "d": {"server": 200},
    }
    active = {
        "d": {"server": 120, "ship": 20},
        "c": {"other": 20},
        "b": {"server": 30},
        "a": {"server": 30},
    }
    row = s.predict(active, old)
    assert row["choices"] == {
        "threshold": ["a", "b"],
        "all_containers": ["a", "b", "c", "d"],
        "min": ["a", "b"],
        "drop": ["a", "b", "d"],
        "empty": [],
    }
    assert row["no_server"] == ["c"]
    assert s.predict(dict(reversed(list(active.items()))), old) == row


def test_no_limit_is_not_zero():
    data = {"x": {"server": None}}
    result = s.predict(data, data)
    assert result["missing"] == [["x", "server"]]
    assert result["choices"] == {
        "threshold": None,
        "min": None,
        "drop": None,
        "all_containers": None,
        "empty": [],
    }
    with pytest.raises(ValueError):
        s.milli({"resources": {"limits": {"cpu": "1m garbage"}}})


def test_apply_deployment_projection_only():
    def patch(*containers):
        body = {"spec": {"template": {"spec": {"containers": list(containers)}}}}
        return {
            "kubectl": [
                "-n",
                "{ns}",
                "patch",
                "deployment",
                "a",
                "--type=strategic",
                "-p",
                json.dumps(body),
            ]
        }

    base = {"a": {"server": 200}, "b": {"server": 300}}
    cfg = {"name": "ship", "resources": {"limits": {"cpu": "20m"}}}
    env = {"name": "server", "env": []}
    scale = {"kubectl": ["-n", "{ns}", "scale", "deployment/b", "--replicas=0"]}
    newer, zero = s.project(base, [patch(env, cfg), scale])
    assert newer == {"a": {"server": 200, "ship": 20}} and zero == ["b"]
    assert base == {"a": {"server": 200}, "b": {"server": 300}}
    with pytest.raises(ValueError):
        s.project(base, [patch(cfg, cfg)])
    with pytest.raises(ValueError):
        s.project(base, [{"kubectl": ["-n", "{ns}", "edit", "service", "a"]}])


def test_cannot_load_holdout():
    with pytest.raises(ValueError):
        s.steps("FT01")
