"""Never disclose literal synthetic authentication settings to either SOP arm."""

import json
from copy import deepcopy

import pytest
from fake_cluster import REDIS_CONF
from sop_config_privacy_replay import CHANNELS, TARGETS, _tools, trial

from triage import config_privacy
from triage.agents import sop_steps
from triage.tools import summarize_configmap, summarize_container_spec

MARKER = "synthetic-only-marker"


@pytest.mark.parametrize("state", TARGETS)
def test_marker_changes_are_invisible_and_diagnosis_still_identifies_the_setting(state):
    first, original = trial(state, MARKER)
    second, revised = trial(state, MARKER + "x" * 8000)
    assert original == revised and original["matched"] == 1
    assert MARKER not in json.dumps(first, ensure_ascii=False)
    assert first == second
    for channel in CHANNELS:
        visible = json.dumps(first[channel], ensure_ascii=False)
        assert config_privacy.HIDDEN in visible
        assert ("requirepass" if state == "redis_requirepass" else "REDIS_PASSWORD=") in visible
    tools = _tools(state, MARKER)
    if state == "redis_requirepass":
        tools.get_configmap("redis-config")
    else:
        tools.get_workload("deployment", TARGETS[state])
    assert MARKER not in repr(tools.trace.events) and MARKER not in repr(tools._cache)


@pytest.mark.parametrize(
    "key",
    [
        "REDIS_PASSWORD",
        "REDISCLI_AUTH",
        "REDIS_PASS",
        "password",
        "APP-Token",
        "api-key",
        "db.passphrase",
        "private_key",
        "client_secret",
        "ACCESS_KEY_ID",
    ],
)
def test_named_literals_are_masked_before_clipping_and_references_remain_distinct(key):
    row = {
        "env": [
            {"name": key, "value": MARKER},
            {"name": key, "valueFrom": {"secretKeyRef": {"name": "redis-auth", "key": "password"}}},
        ]
    }
    saved = deepcopy(row)
    summary = summarize_container_spec(row)
    assert summary["env"] == [key + "=" + config_privacy.HIDDEN, key + " <- secretKeyRef:redis-auth/password"]
    assert row == saved
    cm = summarize_configmap({"data": {key: MARKER * 400}})
    assert cm["data"][key] == config_privacy.HIDDEN and "clipped_keys" not in cm


def test_secret_reference_is_not_evidence_of_a_client_override():
    row = {"name": "REDIS_PASSWORD", "valueFrom": {"secretKeyRef": {"name": "redis-auth", "key": "password"}}}
    container = summarize_container_spec({"env": [row]})
    assert not sop_steps.client_redis_overrides({"containers": [container]})
    direct = {"containers": [{"env": ["REDIS_PASSWORD=" + MARKER, "REDIS_HOST=elsewhere", "REDIS_PORT=123"]}]}
    assert sop_steps.client_redis_overrides(direct) == [
        "REDIS_PASSWORD=" + config_privacy.HIDDEN,
        "REDIS_HOST=elsewhere",
        "REDIS_PORT=123",
    ]


@pytest.mark.parametrize("key", ["requirepass", "ReQuIrEpAsS", "user", "aclfile", "masterauth", "masteruser"])
@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n"])
@pytest.mark.parametrize("space", ["  ", "\t", "\v"])
def test_auth_directives_do_not_hide_ordinary_storage_or_create_new_client_auth_categories(key, newline, space):
    head = REDIS_CONF.replace("\n", newline)
    text = head + " " + key + space + '"first ' + MARKER + '" more' + newline
    result = summarize_configmap({"data": {"redis.conf": text}})["data"]["redis.conf"]
    assert result == head + key.lower() + " " + config_privacy.HIDDEN + newline
    diff = sop_steps.redis_conf_diff(text)
    assert MARKER not in repr(diff)
    assert diff == sop_steps.redis_conf_diff(result)
    assert diff["maxmemory"] == "192mb" and not diff["missing"]
    assert bool(diff["auth_override"]) == (key.lower() in ("requirepass", "user", "aclfile"))


@pytest.mark.parametrize("key", ["users.acl", "private.pem", "client.key"])
def test_opaque_credentials_are_not_disclosed(key):
    assert config_privacy.config_value(key, MARKER) == config_privacy.HIDDEN
