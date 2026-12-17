"""All or no page-local timing assignments. No real records, identifiers or model calls."""

import json
from copy import deepcopy
from itertools import permutations, product

import pytest
from test_checkout_markers import _make, _query

from scripts import log_claim_review as review
from triage import checkout_pairing as pairing


@pytest.mark.parametrize("n", range(1, 5))
def test_all_small_pages_match_an_independent_permutation_oracle(n):
    for labels in product((0, 1), repeat=2 * n):
        if labels.count(0) != n:
            continue
        starts = [i for i, x in enumerate(labels, 1) if x == 0]
        paid = [i for i, x in enumerate(labels, 1) if x == 1]
        oracle = {
            tuple(zip(p, paid, strict=True))
            for p in permutations(starts)
            if all(a < b for a, b in zip(p, paid, strict=True))
        }
        result = pairing._pairings(labels)
        assert len(result) == len(set(result)) and set(result) == oracle


@pytest.mark.parametrize(
    "labels", ([], [0], [1, 0], [0, 1, 2], [0, None], [False, True], [0, 1.0], [0, 1] * 129)
)
def test_no_inferred_missing_rows_or_partial_enumeration(labels):
    assert not pairing._pairings(labels)


def test_boundary_counts_assignments_not_distinct_medians():
    assert len(pairing._pairings([0, 0, 1, 1] * 8)) == 256
    assert not pairing._pairings([0, 0, 1, 1] * 9)
    assert len(pairing._pairings([0, 1] * 128)) == 1
    result = pairing._measure([0, 2, 3, 5], [0, 0, 1, 1])
    assert result == {
        "matchings": 2,
        "pairs_per_matching": 2,
        "shared_pairs": 0,
        "variable_lines": [1, 2, 3, 4],
        "min_twice_median_ns": 6,
        "max_twice_median_ns": 6,
    }


def test_exact_median_bounds_and_shared_lines():
    result = pairing._measure([0, 2, 3, 4, 5, 10], [0, 0, 0, 1, 1, 1])
    assert result["matchings"] == 6
    assert (result["min_twice_median_ns"], result["max_twice_median_ns"]) == (4, 10)
    result = pairing._measure([0, 1, 2, 3, 5, 7], [0, 1, 0, 0, 1, 1])
    assert result["shared_pairs"] == 1 and result["variable_lines"] == [3, 4, 5, 6]
    assert pairing._measure([0, 1, 2, 4], [0, 1, 0, 1])["min_twice_median_ns"] == 3


@pytest.mark.parametrize("stamps", ([0, 0], [2, 1], [1], [1, 2, 3], [1, True], [0, 2.0]))
def test_no_time_ties_or_implicit_casts(stamps):
    assert pairing._measure(stamps, [0, 1]) is None


def _fixture(pattern):
    query = _query(_make(pattern))
    result = query["result"]
    return query, ({"call": 1}, result["params"], (len(pattern), len(pattern), len(pattern), 0))


def _page(raw, pages):
    source = {"call": 4, "pages": [{"phase": "prior", "same_pod": True, "call": 2}]}
    return pairing._compare(raw, pages, source, {"call": 1, "visible_from": 6})


@pytest.mark.parametrize("damage", ("stamp", "count", "pod", "time", "order", "previous", "ok"))
def test_two_pages_are_never_merged_and_prior_damage_is_not_zero(damage):
    query, entry = _fixture("spsspp")
    old, prior = _fixture("spc")
    prior[0]["call"] = 2
    raw = {"tool_calls": [query, old]}
    if damage == "stamp":
        query["result"]["data"] = query["result"]["data"].replace("2025-", "bad-")
    if damage == "count":
        entry = (*entry[:2], (7, 7, 7, 0))
    if damage == "pod":
        query["result"]["data"] = query["result"]["data"].replace('"severity"', '"pod":"other","severity"')
    if damage == "time":
        entry[1]["end_time"] = "2025-01-01T00:00:00Z"
    if damage == "order":
        query["result"]["data"] = query["result"]["data"].replace("[PlaceOrder]", "other")
    if damage == "previous":
        old["result"]["data"] = ""
    before = deepcopy(raw)
    result = _page(raw, {1: entry, 2: prior})
    assert before == raw and not result["rpc_linked"]
    if damage in ("ok", "previous"):
        assert result["timing"]["shared_pairs"] == 1
        assert result["same_prior_markers"] == (2 if damage == "ok" else None)
    else:
        assert result["timing"] is result["same_prior_markers"] is None
    text = json.dumps(result) + str(review._timing(result))
    for private in ("private-", "timestamp", "2025-", "transaction_id", "user_id", "pod_name"):
        assert private not in text


@pytest.mark.parametrize("edit", ("prior", "parallel", "changed", "other", "different_service"))
def test_exact_status_on_the_defect_does_not_qualify_every_other_reference(monkeypatch, edit):
    page = {"phase": "later", "same_pod": True, "exact": True}
    defect = {"status": "exact", "pages": [page], "service": "checkoutservice"}
    if edit in ("prior", "parallel"):
        page["phase"] = edit
    if edit == "changed":
        page["exact"] = False
    if edit == "other":
        page["same_pod"] = False
    if edit == "different_service":
        defect["service"] = "frontend"
    monkeypatch.setattr(pairing.log_claim_evidence, "audit", lambda _: {"rows": [defect]})
    assert pairing.inspect({}) == []


def test_cli_enrichment_is_opt_in_and_preserves_the_original_summary(monkeypatch, tmp_path, capsys):
    from test_log_claim_evidence import _pilot

    monkeypatch.setattr(review.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(review.trajectory_cost, "FILES", ("FL02-r1.json",))
    (tmp_path / "FL02-r1.json").write_text(json.dumps(_pilot()), encoding="utf8")
    review.main(["--json"])
    before = json.loads(capsys.readouterr().out)
    review.main(["--json", "--checkout-pairing"])
    after = json.loads(capsys.readouterr().out)
    assert before["version"] == 1 and after["version"] == 2
    assert before["summary"] == after["summary"]
    assert after["runs"]["FL02-r1"].pop("checkout_retries") == []
    assert before["runs"] == after["runs"] and review.render(before) == review.render(after)
