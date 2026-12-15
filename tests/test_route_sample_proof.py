"""A displayed route count is public before any joined frontend page arrives."""

import json

import pytest
from test_route_snapshot import done, poll
from test_sample_match import data
from test_sample_proof import checkpoint, steps

from triage import (
    checkout_cross,
    route_prompt,
    route_snapshot,
    sample_match,
    sample_proof,
)


def _record(rows, pages, table, **options):
    args = poll(*rows)
    raw = data(args[0], *pages, **options)
    if table != "legacy":
        counts = route_snapshot.capture(*args) if table == "shown" else None
        text = raw["messages"][0]["content"] + "\n\n" + route_prompt.section(args[0], counts)
        raw["messages"][0]["content"] = text
        raw.update(prompt_version="v4", prompt=text, route_count_mode=route_prompt.MODE, route_counts=counts)
    return raw, sample_match.Sample(*args)


def case(all_orders, *, table="shown", page="conflict"):
    # Swapping the 180 ms request leaves the entire old summary unchanged.
    # One of the other slow orders failed, but still belongs in the count.
    order, cart = (180, 100) if all_orders else (100, 180)
    rows = [
        done(1, "POST /cart/checkout", order),
        done(2, "POST /cart/checkout", 250, 500),
        done(3, "POST /cart/checkout", 300),
        done(4, "GET /cart", 50),
        done(5, "GET /cart", 70),
        done(6, "GET /cart", cart),
    ]
    pages = [rows[3:], [rows[-1] | {"http.resp.took_ms": cart + 1}]]
    if page != "conflict":
        pages = [["unreadable"]]
    return _record(rows, pages, table, **({"container": "other"} if page == "frontend" else {}))


@pytest.mark.parametrize("all_orders,slow,answer", [(True, 3, "yes"), (False, 2, "no")])
def test_exact_first_turn_count_survives_withdrawn_log_match(tmp_path, all_orders, slow, answer):
    raw, sample = case(all_orders)
    view = sample_match.diagnose(raw, sample)
    assert view["version"] == 4
    proof = view["proof"]
    assert proof["route_ge180"] == slow
    assert proof["initial"] == {"low": slow, "high": slow, "decision": answer}
    assert proof["first"] == checkpoint(1, [], [])
    assert proof["final"] == checkpoint(3, [], [])
    assert steps(proof) == [(2, [1], 3, slow, slow, answer), (3, [2], 2, slow, slow, answer)]
    note = sample_match.markdown(view)
    assert "初始路由表" in note and "被撤回" not in note and "只需初始摘要" not in note
    assert all(token not in json.dumps(view) + note for token in ("private-", "2026-", "/cart"))
    sample_match.publish(tmp_path, raw, sample)
    assert sample_match.restore(tmp_path, raw) == {**view, "saved": True}


def test_zero_checkout_count_is_known_but_no_slow_requests_still_abstains():
    pages = [[done(9)]]
    view = sample_match.diagnose(*_record([done(1, ms=180)], pages, "shown"))
    assert view["matched"] == view["proof"]["route_ge180"] == 0
    assert view["proof"]["initial"] == {"low": 0, "high": 0, "decision": "no"}
    assert "proof" not in sample_match.diagnose(*_record([done(1, ms=179)], pages, "shown"))


@pytest.mark.parametrize("table", ["legacy", "unavailable"])
def test_without_a_count_the_tool_still_matters_and_can_lose_support(tmp_path, table):
    raw, sample = case(False, table=table)
    view = sample_match.diagnose(raw, sample)
    proof = view["proof"]
    assert view["version"] == 3 and "route_ge180" not in proof
    assert proof["initial"] == {"low": 2, "high": 3, "decision": "unknown"}
    assert proof["first"] == checkpoint(2, [1], [1]) and proof["final"] is None
    sample_match.publish(tmp_path, raw, sample)
    assert sample_match.restore(tmp_path, raw) == {**view, "saved": True}


@pytest.mark.parametrize("bad", ["hidden", "edited", "mode", "counts"])
def test_unverified_table_cannot_support_a_private_comparison(bad):
    raw, sample = case(True)
    if bad == "hidden":
        raw["messages"][0]["content"] = raw["prompt"].split("\n\n")[0]
    elif bad == "edited":
        raw["messages"][0]["content"] = raw["prompt"].replace("≥180且5xx", ">180且5xx")
    else:
        raw.pop("route_count_mode" if bad == "mode" else "route_counts")
    view = sample_match.diagnose(raw, sample)
    assert view["reason"] == "measurement" and "matrix" not in view and "proof" not in view


@pytest.mark.parametrize("page", ["frontend", "completions"])
def test_matrix_conflicts_block_live_and_saved_comparisons_even_without_usable_pages(tmp_path, page):
    raw, sample = case(False, page=page)
    other, wrong = case(True, page=page)
    assert raw["before"] == other["before"] and checkout_cross.valid(wrong._matrix, raw["before"])
    rejected = sample_match.diagnose(raw, wrong)
    assert rejected["reason"] == "measurement" and "matrix" not in rejected
    path = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    valid = sample_match.restore(tmp_path, raw)
    assert valid["version"] == 2 and valid["reason"] == page and "proof" not in valid
    path.write_text(json.dumps(json.loads(path.read_bytes()) | {"matrix": wrong._matrix}), encoding="utf8")
    rejected = sample_match.restore(tmp_path, raw)
    assert rejected["reason"] == "invalid" and "matrix" not in rejected


@pytest.mark.parametrize("edit", ["count", "attribution", "old_proof", "strict_threshold"])
def test_resealing_cannot_change_the_initial_evidence(tmp_path, edit):
    raw, sample = case(edit == "strict_threshold")
    path = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    view = json.loads(path.read_bytes())
    proof = view.pop("proof")
    view["version"] = 2
    if edit == "count":
        proof["route_ge180"] = 3
    elif edit == "attribution":
        proof["first"] = checkpoint(2, [1], [1])
    elif edit == "strict_threshold":
        # The count >=180 did not change, but min_ms=180 rules out three strictly above it.
        view["matrix"]["checkout"] = [0, 0, 3]
        assert checkout_cross.valid(view["matrix"], raw["before"])
    else:
        proof = sample_match.diagnose(*case(False, table="legacy"))["proof"]
    proof.pop("checksum")
    path.write_text(json.dumps(sample_proof._seal(view, proof)), encoding="utf8")
    assert sample_match.restore(tmp_path, raw)["reason"] == "invalid"
