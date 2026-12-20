"""The loopback fixture never chooses a container for the client. No kubectl required."""

import json

import kubectl_log_replay as lab
import pytest


@pytest.mark.parametrize(
    "args",
    [
        "",
        "previous=true",
        "container=x",
        "container=worker&container=helper",
        "container=helper&timeout=10s",
        "container=helper&arbitrary=1",
    ],
)
def test_reject_missing_or_unexpected_queries(args):
    scene = lab.Scene(default="helper")
    with pytest.raises(ValueError):
        scene.log(args)
    assert not scene.reads


def test_environment_and_configuration_are_isolated(tmp_path, monkeypatch):
    for name in ("KUBECONFIG", "KUBERNETES_SERVICE_HOST", "HTTPS_PROXY", "http_proxy", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, "unused-private-value")
    host = "http://127.0.0.1:7001"
    env, args = lab.isolated(tmp_path, host)
    assert "unused-private-value" not in repr((args, env))
    assert env["KUBECTL_KUBERC"] == "false" and env["NO_PROXY"] == "127.0.0.1"
    assert env["KUBECONFIG"] == args[args.index("--kubeconfig") + 1]
    assert args[args.index("--server") + 1] == host
    config = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert config["users"] == [{"name": "empty", "user": {}}]
    assert config["clusters"] == [{"name": "fixture", "cluster": {"server": host}}]


def test_no_launcher_for_a_relative_or_unknown_binary(tmp_path):
    for path in ("kubectl", tmp_path / "absent"):
        with pytest.raises(ValueError), lab.endpoint(path):
            pytest.fail("must not launch a process")


@pytest.mark.parametrize("name", lab.NAMES)
@pytest.mark.parametrize("previous", [False, True])
@pytest.mark.parametrize("failed", lab.NAMES)
def test_selected_route_controls_the_response_even_if_annotation_disagrees(name, previous, failed):
    scene = lab.Scene(default="helper", failed=failed)
    query = "container=" + name + "&timeout=4s&timestamps=true" + ("&previous=true" if previous else "")
    status, body = scene.log(query)
    assert scene.reads == [(name, previous, None, ["true"])]
    if previous and name == failed:
        assert status == 400 and body["reason"] == "BadRequest" and name in body["message"]
    else:
        assert status == 200 and body == lab.STAMP + " " + lab.marker(name, previous) + "\n"
