"""The standalone check ends at actual replies. Never add a synthetic model turn."""

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from test_decision_drift_observer import _rows
from test_decision_log_time import _time
from test_decision_ports import GUARDED, PARTIAL, _failure
from test_drift_example import _demo
from test_drift_first_verified import _example
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from triage import drift_prompt


def test_tool_ending_prefix_and_explicit_cut_agree_without_waiting_for_an_answer(tmp_path):
    data = _example()
    data["messages"][-1]["content"] = "UNRELATED FUTURE RESPONSE"
    body = _demo(tmp_path, "--after-replies", "1", "--json", data=data)
    data["messages"].pop()
    assert _demo(tmp_path, "--after-replies", "--json", data=data) == body
    result = json.loads(body)
    assert result["turn"] == 1 and result["replies"] == 2
    assert [(v["issued"], v["verified_by"]) for v in result["actions"]] == [(1, "reply"), (2, "draft")]
    assert "UNRELATED" not in body and "verified_from" not in body
    text = _demo(tmp_path, "--after-replies", data=data)
    assert "第 1 轮的 2 个回包已收齐" in text and "第 2 轮" not in text
    assert "#1" in text and "#2" in text and "地址字符串" in text and "第 2 列" in text


def test_no_change_to_history_and_no_stale_or_ambiguous_findings(tmp_path):
    h = _raw(
        [query(IP, err=BAD_IP)],
        [query(IP, err=BAD_IP), _failure(PARTIAL)],
        [query(ADDRESS)],
        [_failure(GUARDED), _time()],
    )["messages"]
    before = deepcopy(h)
    kinds = []
    for t in range(1, 5):
        batch = cli._after_replies(h, t, verify=True)
        kinds.append([(v["issued"], v["kind"]) for v in batch["actions"]])
    assert kinds == [
        [(1, "address_index")],
        [(2, "repeated_address_access")],
        [],
        [(5, "nested_port_iteration"), (6, "literal_log_time")],
    ]
    assert h == before
    data = {"messages": h, "compacted": False}
    assert "本批没有足够证据定位问题" in _demo(tmp_path, "--after-replies", "3", data=data)


def test_first_and_last_affected_turn_are_different_questions():
    rows = _rows()
    batch = drift_prompt.verified_batch(rows[:-1], compacted=False)
    assert [item["issued"] for item in batch["actions"]] == [1, 3]
    assert all(item["kind"] == "empty_by_construction" for item in batch["actions"])
    with pytest.raises(ValueError):
        drift_prompt.verified_batch(rows[:-1], compacted=0)


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "duplicate",
        "swapped",
        "multimodal",
        "compacted",
        "marker",
        "counter",
        "signature",
        "choice",
        "terminal",
        "outside",
        "negative",
        "zero",
        "mix",
        "badid",
    ],
)
def test_invalid_or_incomplete_request_never_prints_partial_output(tmp_path, damage):
    data = _example()
    h = data["messages"]
    h.pop()
    h[0]["content"] = "never print the original incident"
    options = []
    if damage == "missing":
        h.pop()
    elif damage == "duplicate":
        h.append(deepcopy(h[-1]))
    elif damage == "swapped":
        h[-2]["name"] = h[-1]["name"]
    elif damage == "multimodal":
        h[-1]["content"] = []
    elif damage == "compacted":
        data["compacted"] = True
    elif damage == "marker":
        h[-2]["content"] += drift_prompt._VERIFIED
    elif damage == "counter":
        h[-1]["token_count"] = True
    elif damage == "signature":
        h[-1]["signature"] = "signed"
    elif damage == "choice":
        h.append({"role": "assistant", "content": "unexpected"})
    elif damage == "terminal":
        h.append({"role": "assistant", "content": "final"})
        options = ["2"]
    elif damage in ("outside", "negative", "zero"):
        options = [{"outside": "3", "negative": "-1", "zero": "0"}[damage]]
    elif damage == "mix":
        options = ["--first-verified"]
    elif damage == "badid":
        h[-1]["tool_call_id"] = "unknown"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-I",
            "-S",
            str(Path(cli.__file__).resolve()),
            "--stdin",
            "--after-replies",
            *options,
        ],
        check=False,
        input=json.dumps(data).encode(),
        cwd=tmp_path,
        timeout=30,
        capture_output=True,
    )
    assert result.returncode == 2 and not result.stdout
    assert b"never print" not in result.stderr and b"Traceback" not in result.stderr
    assert not list(tmp_path.iterdir())
