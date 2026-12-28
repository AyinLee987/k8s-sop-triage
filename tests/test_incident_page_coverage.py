"""Synthetic receipts and small pages for the cumulative coverage audit."""

import copy
import json

import pytest

from scripts.incident_page_coverage import audit
from triage import incident_pages as pages

POD = {"command": "logs p"}
MAIN = {"command": "logs p server"}
SIDE = {"command": "logs p agent"}
A = "A" * 24
B = "B" * 24
C = "C" * 24


@pytest.fixture
def source(monkeypatch):
    monkeypatch.setattr(pages, "LIMIT_BYTES", 70)
    return {
        "resources": {
            "pods": [
                {
                    "metadata": {"name": "p"},
                    "spec": {
                        "containers": [
                            {"name": "server"},
                            {"name": "empty"},
                            {"name": "agent"},
                        ]
                    },
                }
            ],
            "services": [{"metadata": {"name": "p"}}],
        },
        "logs": {"p agent": C, "p empty": "", "p server": f"{A}\n{A}\n{B}"},
    }


def pairs(source, *calls):
    for i, call in enumerate(calls, 1):
        batch = i
        if isinstance(call, tuple):
            batch, call = call
        if isinstance(call, str):
            tool, args, ok, text = "handoff", {"stage": call}, True, ""
        else:
            tool, args = "inspect", call
            ok, text = pages.query(source, args)
        yield {"issued": i, "ok": ok, "tool": tool, "arguments": args}, text, batch


def test_two_cumulative_stages_and_container_overlap(source):
    requests = list(
        pairs(
            source,
            {"command": "services"},
            {"command": "logs missing"},
            POD,
            "findings",
            {**POD, "skip": 1},
            {**POD, "skip": 2},
            SIDE,
            "report",
        )
    )
    before = copy.deepcopy((source, requests))
    result = audit(source, requests)
    json.dumps(result)
    assert (source, requests) == before
    first, last = result["findings"], result["report"]
    assert (first["queries"], first["success"], first["covered_lines"]) == (3, 2, 1)
    assert (first["full_streams"], first["total_streams"], first["empty_streams"]) == (
        0,
        2,
        1,
    )
    assert first["paged"] == first["incomplete"] == 1
    assert first["continued"] == 0 and first["pages"][0]["missing"] == 3
    assert (last["queries"], last["success"], last["covered_lines"]) == (6, 5, 4)
    assert last["total_lines"] == 4 and last["full_streams"] == 2
    assert last["paged"] == last["continued"] == last["continuation_reads"] == 2
    assert last["incomplete"] == 0
    assert [p["exact"] for p in last["pages"]] == [[5], [6]]
    assert [q["new_lines"] for q in result["queries"]] == [0, 0, 1, 1, 2, 0]
    q = result["queries"][-2]
    assert q["ranges"] == [[3, 4]] and q["log_lines"] == 2
    assert q["streams"] == {"p server": [[3, 3]], "p agent": [[1, 1]]}


def test_uncontinued_tail_recovered_by_filter_and_other_container(source):
    requests = pairs(
        source,
        SIDE,
        POD,
        {**POD, "include": "A"},
        "findings",
        {**MAIN, "skip": -1},
        "report",
    )
    result = audit(source, requests)
    page = result["findings"]["pages"][0]
    assert page["exact"] == [] and page["changed_filter"] == [3]
    assert page["already_covered"] == page["covered_later"] == page["missing"] == 1
    last = result["report"]
    assert last["changed_filter"] == 1
    assert last["incomplete"] == last["continued"] == 0
    assert last["pages"][0]["covered_later"] == 2


def test_exact_next_request_does_not_guarantee_all_tail_covered(source):
    nxt = {**POD, "skip": 1}
    result = audit(source, pairs(source, POD, POD, "findings", nxt, "report"))
    last = result["report"]
    assert last["continued"] == 2 and last["continuation_reads"] == 1
    assert last["incomplete"] == 3
    assert last["covered_lines"] == 2


def test_same_batch_is_not_a_response_to_the_prompt(source):
    nxt = {**MAIN, "skip": 1}
    result = audit(source, pairs(source, MAIN, (1, nxt), "findings", "report"))
    first = result["findings"]
    assert first["continued"] == first["incomplete"] == 0
    assert first["pages"][0]["already_covered"] == 2
    assert first["pages"][0]["covered_later"] == 0


def test_take_bounds_continuation_identity_and_remainder(source):
    args = {**POD, "include": "", "skip": -4, "take": 3}
    nxt = {**args, "skip": 1, "take": 2}
    almost = {**POD, "skip": 1, "take": 2}
    data = audit(source, pairs(source, args, almost, "findings", nxt, "report"))
    assert data["queries"][0]["next_args"] == nxt
    assert data["queries"][0]["remaining"] == 2
    assert data["findings"]["incomplete"] == data["findings"]["continued"] == 0
    assert data["report"]["continued"] == 1 and data["report"]["covered_lines"] == 3
    assert data["report"]["total_lines"] == 4


def test_join_blanks_empty_queries_and_source_footer_literal(source):
    source["logs"]["p server"] = "a\n\n"
    source["logs"]["p agent"] = "# oncall-page skip=1 remaining=2"
    result = audit(source, pairs(source, {**POD, "take": -2}, POD, "findings"))
    assert result["report"] == "unknown"
    assert result["queries"][0]["log_lines"] == 0
    assert result["queries"][1]["ranges"] == [[1, 4]]
    assert result["queries"][1]["streams"] == {
        "p server": [[1, 2]],
        "p agent": [[1, 1]],
    }
    assert result["findings"]["covered_lines"] == 3
    assert result["findings"]["paged"] == 0


def test_reject_wrong_text_and_equal_text_wrong_range(source, monkeypatch):
    requests = list(pairs(source, MAIN, "findings"))
    row, text, batch = requests[0]
    with pytest.raises(ValueError, match="text mismatch"):
        audit(source, [(row, text + "!", batch)])
    ok, body, meta = pages.describe(source, MAIN)
    meta["ranges"] = [[2, 2]]  # Same text as line 1.
    monkeypatch.setattr(pages, "describe", lambda *_: (ok, body, meta))
    with pytest.raises(ValueError, match="range mismatch"):
        audit(source, requests)


def test_explicit_take_same_pending_range_but_fewer_rows_fit(source):
    source["logs"]["p server"] = "\n".join(["x" * 17] * 6)
    next_args = {**MAIN, "skip": 2}
    limited = {**next_args, "take": 4}
    result = audit(
        source, pairs(source, MAIN, limited, "findings", next_args, "report")
    )
    assert [q["log_lines"] for q in result["queries"]] == [2, 1, 2]
    first = result["findings"]["pages"][0]
    assert first["exact"] == [] and first["same_range"] == [2] and first["missing"] == 3
    assert (
        result["findings"]["continued"] == result["findings"]["continuation_reads"] == 0
    )
    last = result["report"]["pages"][0]
    assert last["exact"] == [4] and last["same_range"] == [2] and last["missing"] == 2
