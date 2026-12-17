"""The source path decides which readiness question to ask before dispatch."""

from __future__ import annotations

import json
import subprocess
import sys
from copy import deepcopy

import pytest
from test_dispatch_budget import _quote
from test_dispatch_review_cli import _CLI, _invoke, _json
from test_endpoint_dispatch import CORRECT, SECOND, _prefix
from test_endpoint_query import ADDRESS, IP, query
from test_trajectory_cost import SECRET

from triage import decision_review, dispatch_review, query_preflight

_MEMBERS = ".items[]|{ready:[.endpoints[]?|{ips:.addresses,ready:.conditions.ready}]}"
_NESTED = ".items[]|{members:[.endpoints[]?|{ready:.addresses}]}"


def _pending(expr):
    return _prefix([query(expr)])[0]


def _review(prefix):
    pristine = deepcopy(prefix)
    plan = dispatch_review.plan(prefix, address_states=True)
    live = decision_review.review(prefix, address_states=True)
    assert prefix == pristine
    assert plan.state == "ready" and live["state"] == "tools"
    assert plan.summary()["items"] == live["notices"]
    assert not any(s in json.dumps(live) for s in ("jq_expr", "tool_call_id", SECRET, ".addresses", "private-"))
    return live


@pytest.mark.parametrize(
    "expr",
    [
        IP,
        IP.replace("ready", "READY"),
        SECOND.replace("peers", "ReAdy"),
        _NESTED.replace(".addresses", "[.addresses[]?.ip]"),
    ],
)
def test_address_error_and_ready_alias_share_a_single_notice(expr):
    prefix = _pending(expr)
    (item,) = _review(prefix)["notices"]
    assert item["action"] == "verify" and item["reason"] == "address_index" and not item["prior"]
    assert query_preflight.ADVICE["address_index"] in item["advice"]
    assert item["advice"].count(query_preflight.ADDRESS_STATES) == 1


@pytest.mark.parametrize(
    "expr",
    [ADDRESS, ADDRESS.replace("ready", "Ready"), _NESTED, _MEMBERS.replace(",ready:.conditions.ready", "")],
)
def test_warn_before_a_first_unfiltered_lookup_without_adding_an_edit(expr):
    prefix = _pending(expr)
    assert not dispatch_review.plan(prefix, static_checks=True).items
    note = _review(prefix)
    (item,) = note["notices"]
    assert item["reason"] == "readiness_not_filtered" and item["action"] == "verify"
    assert item["advice"] == query_preflight.ADDRESS_STATES and note["candidate"]["state"] == "none"


@pytest.mark.parametrize(
    "expr",
    [
        _MEMBERS,
        _MEMBERS.replace(".conditions.ready", ".conditions"),
        _NESTED.replace(".addresses", ".addresses,r:.conditions.ready"),
    ],
)
def test_when_members_already_have_flags_use_them_instead_of_requesting_another_column(expr):
    (item,) = _review(_pending(expr))["notices"]
    assert item["advice"] == query_preflight.MEMBER_STATES and "返回" not in item["advice"]


@pytest.mark.parametrize(
    "expr",
    [
        CORRECT,
        ".items[]|{ready:[.endpoints[]?.conditions.ready]}",
        _MEMBERS.replace("{ready:", "{members:"),
        CORRECT.replace("|", '|select(.metadata.name=="ready")|'),
        ADDRESS.replace("ready", "not_ready"),
        ADDRESS + "|unsupported",
    ],
)
def test_boolean_sources_and_unrelated_aliases_never_trigger_address_advice(expr):
    assert not _review(_pending(expr))["notices"]


def test_history_reference_and_original_reason_are_preserved():
    prefix = _prefix([query(IP)], [query(ADDRESS)])[0]
    (previous,) = dispatch_review.plan(prefix, static_checks=True).items
    (current,) = _review(prefix)["notices"]
    assert current == {**previous.summary, "advice": query_preflight.ADDRESS_STATES}
    assert current["prior"] == [1]


def test_new_notice_means_a_quote_candidate_is_no_longer_isolated():
    prefix = _quote()
    peer = _pending(ADDRESS)[-1]["tool_calls"][0]
    peer["id"] = "second"
    prefix[-1]["tool_calls"].append(peer)
    previous = decision_review.review(prefix)
    live = _review(prefix)
    assert previous["candidate"]["sibling_notices"] == 0
    assert live["candidate"] == {**previous["candidate"], "sibling_notices": 1}
    assert len(live["notices"]) == 2


@pytest.mark.parametrize("bad", [0, 1, None, "true", []])
def test_unknown_modes_are_invalid(bad):
    prefix = _pending(IP)
    assert dispatch_review.plan(prefix, address_states=bad).state == "invalid"
    assert decision_review.review(prefix, address_states=bad)["state"] == "invalid"


def test_unquoted_filter_does_not_hide_a_readiness_problem():
    prefix = _pending(ADDRESS)
    fn = prefix[-1]["tool_calls"][0]["function"]
    fn["arguments"] = fn["arguments"].replace('"label_selector": null', '"label_selector": app=frontend')
    assert decision_review.review(prefix)["candidate"]["state"] == "candidate"
    note = _review(prefix)
    (item,) = note["notices"]
    assert item["reason"] == "check_repaired" and item["category"] == "arguments"
    assert query_preflight.ADDRESS_STATES in item["advice"]
    assert note["candidate"]["state"] == "held"


def test_cli_wire_and_stdin_modes_never_need_the_reply(tmp_path):
    prefix = _pending(IP)
    live = _review(prefix)
    packet = _json(tmp_path, prefix, "--address-states")
    assert packet["version"] == 3 and packet["static_checks"] and packet["address_states"]
    assert packet["reviews"][0]["items"] == live["notices"]
    proc = subprocess.run(
        [sys.executable, "-B", "-I", "-S", str(_CLI), "--jsonl", "--address-states"],
        cwd=tmp_path,
        input=(json.dumps(prefix) + "\n").encode(),
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0 and json.loads(proc.stdout) == {"sequence": 1, "review": live}
    assert not proc.stderr and SECRET.encode() not in proc.stdout
    assert _invoke(tmp_path, prefix, "--address-states", "--answer-format").returncode == 2
