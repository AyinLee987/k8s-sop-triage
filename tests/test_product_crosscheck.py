import json
from base64 import b64encode
from dataclasses import replace

import pytest
from test_product_page import PRODUCTS, REQUEST, SESSION, page
from test_product_review import BODY, LIST, PRIVATE, events, log_bytes
from test_product_spans import _capture

from experiments.business.product_crosscheck import exercise
from triage.product_crosscheck import ClientPage, crosscheck

DETAIL = f"failed to get recommended product info (#{PRODUCTS[0]}): {LIST}"


def _case(loss=False):
    cap = _capture(int(loss))
    pages = []
    logs = []
    for i, (t, error) in enumerate(zip(cap["tickets"], [None, LIST, DETAIL], strict=True)):
        session = SESSION[:-1] + str(i)
        request = REQUEST[:-1] + str(i)
        body = page(session, () if error else PRODUCTS, request=request).encode()
        pages.append(ClientPage(t["parent"], 200, body, session))
        logs.extend([{**r, "session": session, "http.req.id": request} for r in events(body, error)])
        t["bytes"] = len(body)
        for b in cap["batches"]:
            for r in b:
                if r["parent"] == t["parent"]:
                    r["bytes"] = len(body)
    return cap, pages, logs


@pytest.mark.parametrize("loss", [False, True])
def test_two_sources_under_controlled_interventions(loss):
    cap, pages, rows = _case(loss)
    cap["browser"] = {
        "pages": [
            {
                "parent": p.parent,
                "session": p.session,
                "http": p.http_status,
                "body": b64encode(p.body).decode(),
            }
            for p in pages[::-1]
        ],
        "logs": b64encode(log_bytes(rows)).decode(),
    }
    report = exercise(cap, partial=loss)
    assert report["as_observed"]["checks"][0] == ("detail_log_only" if loss else "compatible")
    assert report["missing_detail_field"]["checks"][0] == "log_inconclusive"
    assert report["stripped_detail_prefix"]["checks"][0] == "conflict"
    if not loss:
        assert report["exchanged_errors"]["checks"] == report["exchanged_http"]["checks"]


def test_no_private_material_in_output_and_no_claim_about_ordinal():
    cap, pages, rows = _case()
    result = crosscheck(pages, log_bytes(rows), cap["batches"], expected_cards=4)
    assert [r["warning_line"] for r in result] == [None, 6, 10]
    assert [r["handoff"] for r in result] == [None, "ListRecommendations", "GetProduct"]
    for value in (PRIVATE, "b05e0001", "22222222", PRODUCTS[0], "attempt", "detail_attempt"):
        assert value not in json.dumps(result)
    assert "b05e0001" not in repr(pages)


def test_crosscheck_requires_both_method_and_code():
    cap, pages, rows = _case()
    rows[9]["error"] = DETAIL.replace("Unavailable", "NotFound")
    answer = crosscheck(pages, log_bytes(rows), cap["batches"], expected_cards=4)[-1]
    assert answer["log_stage"] == "detail_rpc"
    assert answer["check"] == "conflict"
    assert answer["handoff"] is None


def test_partial_success_controls_more_than_one_missing_rpc():
    cap, pages, rows = _case(True)
    # A truncated detail error can look like an unwrapped list failure.
    rows[9]["error"] = LIST
    calls = cap["tickets"][-1]["received"]

    def drop(*indexes):
        mask = {calls[i]["id"] for i in indexes}
        batches = [[s for s in b if s["id"] not in mask] for b in cap["batches"]]
        return crosscheck(pages, log_bytes(rows), batches, expected_cards=4)[-1]

    assert drop()["check"] == "conflict"
    # Even if the successful list call was also lost, multiple GetProducts
    # contradict the purported list failure in this specific frontend.
    assert drop(4)["check"] == "conflict"
    # If every distinguishing observation disappears the log can still mislead.
    assert drop(4, 5, 6, 7, 8)["check"] == "error_not_seen"
    assert drop(4, 5, 6, 7, 8)["log_stage"] == "list_rpc"
    assert drop(4, 5, 6, 7, 8)["handoff"] is None


def test_duplicate_response_competing_claims_do_not_get_confirmed():
    cap, pages, rows = _case()
    pages[1] = replace(pages[2], parent=pages[1].parent)
    checked = crosscheck(pages, log_bytes(rows), cap["batches"], expected_cards=4)
    assert [r["check"] for r in checked[1:]] == ["unlinked", "unlinked"]
    assert all(r["handoff"] is None for r in checked)


@pytest.mark.parametrize("issue", ["parent", "bytes", "page", "competing", "ad", "no_trace"])
def test_cannot_hide_inconsistency_behind_matching_warning(issue):
    cap, pages, rows = _case()
    batches = cap["batches"]
    last = cap["tickets"][-1]
    spans = {r["id"]: r for b in batches for r in b}
    if issue == "parent":
        pages[-1] = replace(pages[-1], parent=pages[1].parent)
    elif issue == "bytes":
        next(r for r in spans.values() if r["parent"] == pages[-1].parent)["bytes"] += 1
    elif issue == "page":
        pages[-1] = replace(pages[-1], body=BODY)
    elif issue == "competing":
        spans[last["received"][4]["id"]]["code"] = 14
    elif issue == "ad":
        spans[last["received"][-1]["id"]]["code"] = 14
    else:
        batches = []
    result = crosscheck(pages, log_bytes(rows), batches, expected_cards=4)[-1]
    assert result["handoff"] is None
    assert result["check"] == {"competing": "conflict", "ad": "other_failure"}.get(issue, "unlinked")
    if issue != "page":
        assert result["log_stage"] == "detail_rpc"
    if result["check"] == "unlinked":
        assert result["trace_errors"] is None


@pytest.mark.parametrize("keep,allow", [([4], True), ([0, 5], True), ([0], False), ([], False)])
def test_partial_detail_requires_evidence_the_list_returned(keep, allow):
    cap, pages, rows = _case(True)
    calls = cap["tickets"][-1]["received"]
    mask = {r["id"] for i, r in enumerate(calls) if i not in keep}
    trace = [[r for r in b if r["id"] not in mask] for b in cap["batches"]]
    result = crosscheck(pages, log_bytes(rows), trace + trace, expected_cards=4)[-1]
    assert result["log_stage"] == "detail_rpc"
    assert result["trace_errors"] == []
    assert result["handoff"] == ("GetProduct" if allow else None)


def test_dropping_the_only_list_failure_costs_a_correct_handoff():
    cap, pages, rows = _case()
    omitted = cap["tickets"][1]["received"][4]["id"]
    trace = [[r for r in b if r["id"] != omitted] for b in cap["batches"]]
    result = crosscheck(pages, log_bytes(rows), trace, expected_cards=4)[1]
    assert result["log_stage"] == "list_rpc" and result["check"] == "error_not_seen"
    assert result["handoff"] is None
