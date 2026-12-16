"""A request ID may be visible before a completion, with or without an error."""

import json

from test_log_reduced import LOW, done, fixture
from test_visible_failures import pair

from experiments.log_sample import novelty as n
from experiments.log_sample import reduced


def test_three_kinds_are_disjoint_and_the_business_subset_is_separate():
    prior = json.dumps(pair("a")[0])
    other = json.dumps({"http.req.id": "b", "message": "request started"})
    invalid_route = json.dumps(pair("d", **{"http.req.path": "/not-a-business-route"})[1])
    rows = [fixture(done("a"), done("b"), done("c"), invalid_route), fixture(tail=[prior, other])]
    data = n.evaluate(rows)
    assert data["all"]["requests"] == 4
    assert data["error_seen"]["requests"] == 1 and data["id_seen"]["requests"] == 1
    assert data["no_id_seen"]["requests"] == 2
    assert data["business"]["requests"] == 3 and data["business_no_id_seen"]["requests"] == 1
    assert data["all"]["visible_requests"] == "4"
    assert "private" not in json.dumps(data)


def test_prior_completion_conflicting_and_invalid_rows_cannot_create_an_extra_5xx():
    row = fixture(
        done("a"),
        done("b"),
        done("c"),
        tail=[
            done("a"),
            done("b", status=200),
            '{"http.req.id":"c","message":"request error","message":"duplicate"}',
        ],
    )
    data = n.evaluate([row])
    assert data["unparsed_tail_lines"] == 1
    assert not any(data[k]["requests"] for k in n.GROUPS)


def test_invalid_and_nested_text_are_not_id_evidence():
    rows = [fixture(done("sample"), tail=["not json", json.dumps({"message": {"http.req.id": "sample"}})])]
    data = n.evaluate(rows)
    assert data["no_id_seen"]["requests"] == 1 and data["unparsed_tail_lines"] == 1


def test_one_page_upper_bound_is_not_the_union_and_accounting_reconciles():
    pages = [fixture(done("a"), done("b")), fixture(done("a"), done("c")), fixture(LOW)]
    data = n.evaluate(pages)
    assert data["all"]["best_page"] == 2 and data["all"]["requests"] == 3
    assert data["all"]["random_requests"] == "4/3" and data["all"]["random_hit"] == "2/3"
    base = reduced.evaluate(pages, compare_visible=True)
    for method in n.METHODS:
        assert data["all"][method + "_hit"] == base[method]["hit"]
        assert data["all"][method + "_requests"] == base[method]["requests"]
    combined = n.summarize([data, n.evaluate([])])
    assert combined["runs"] == 2 and combined["all"]["random_requests"] == "4/3"
    assert "0.67 / 1.33" in n.render(combined)
