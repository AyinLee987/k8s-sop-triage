"""HTTP attribution, honest unknowns and budgeted replay without a running lab."""

import copy
import json
import random
from itertools import combinations

import pytest
from test_basket_capture import capture

from experiments.business import basket_cases as cases
from experiments.business import basket_controls, basket_score
from triage import basket_review as review

POOL = cases.validated(capture())


def project(index, ops=review.OPS, seed=132):
    return cases.project(POOL, POOL[index], ops, random.Random(seed))


def observe(pages, *ops):
    return [{"op": op, "reply": pages[op]} for op in ops]


def test_no_answers_in_public_projection_and_coverage_does_not_pick_the_target():
    base = capture()
    first = cases.compose(base, 20)
    base["trials"].reverse()
    assert cases.compose(base, 20) == first
    assert cases.compose(base, 21) != first
    tasks, pages, key = first
    assert len(tasks) == 16 and tasks.keys() == pages.keys() == key.keys()
    assert len({tuple(t["sources"]) for t in tasks.values()}) == 16
    for t, task in tasks.items():
        assert task["client"] == [["POST", "/cart", 500], ["POST", "/cart/checkout", 200]]
        assert set(pages[t]) == set(task["sources"])
        assert pages[t]["http"]["slot"] == key[t]["actual"][0]
        for op, reply in pages[t].items():
            if op != "http":
                assert len(reply) == 3 and pages[t]["http"]["slot"] in reply
    text = json.dumps([tasks, pages])
    for private in [
        "before_write",
        "after_write",
        "view_failure",
        "round",
        "policy",
        "ms",
        "actual",
        "proofs",
        "seed",
    ]:
        assert f'"{private}"' not in text


def test_public_pages_and_decoys_cannot_distinguish_opposite_outcomes():
    for sources in cases._sources():
        for left, right in combinations(range(len(POOL)), 2):
            task1, p1, k1 = project(left, sources)
            task2, p2, k2 = project(right, sources)
            equivalent = all(
                POOL[left][review.OPS.index(name)] == POOL[right][review.OPS.index(name)] for name in sources
            )
            assert task1 == task2
            assert (json.dumps(p1) == json.dumps(p2)) == equivalent
            if equivalent:
                assert k1["expected"] == k2["expected"]
                assert k1["proofs"] == k2["proofs"]


def test_all_coverage_patterns_with_all_observed_targets_have_bounded_recovery():
    tasks, pages, key = cases.compose(capture(), 4, exhaustive=True)
    histories = {t: [] for t in tasks}
    answers = {t: [None] * 4 for t in tasks}
    out = review.compare(tasks, pages, histories, answers)
    summary, _ = basket_score.summarize(out, key)
    assert summary["tickets"] == 144
    assert summary["totals"]["recovery"]["accepted"] == 144
    assert (
        summary["totals"]["recovery"]["queries"] == sum(min(map(len, k["proofs"])) for k in key.values()) == 301
    )
    assert summary["totals"]["recovery"]["unknown_control"] == 41
    for t, session in out.items():
        assert not histories[t] and answers[t] == [None] * 4
        after = session["recovery"]
        assert after["answer"] == key[t]["expected"] and len(after["added"]) <= 3
        for i, field in [(2, "added"), (3, "order")]:
            alternatives = session["diagnostic"]["alternatives"]
            if key[t]["expected"][i] is not None:
                assert field not in alternatives
            else:
                a, b = alternatives[field]
                assert a[field] != b[field]
                assert all(a[op] == b[op] for op in ("before", "order", "charge") if op in tasks[t]["sources"])


def test_order_with_two_a_does_not_prove_a_write_or_its_absence():
    sources = ("http", "order", "charge")
    outputs = []
    for index in (1, 3):
        _, pages, key = project(index, sources)
        transcript = observe(pages, "http", "order")
        guessed = key["expected"][:]
        guessed[2] = True
        result = review.review(sources, transcript, guessed, lambda _: pytest.fail("no extra queries"))
        assert result["closed"]["answer"] == [guessed[0], "POST", None, [2, 0]]
        assert result["diagnostic"]["first"] == {"step": 3, "reason": "unsupported_answer", "fields": ["added"]}
        detail = basket_score.grade(key, transcript, guessed)
        assert detail["lucky_guess"] == (index == 1) and not detail["accepted"]
        outputs.append(result)
    assert outputs[0] == outputs[1]


def test_window_binding_is_required_even_if_order_alone_seems_dispositive():
    ticket, pages, key = project(0)
    rows = observe(pages, "order", "charge", "write")
    actual = key["actual"]
    scored = basket_score.grade(key, rows, actual)
    assert scored["correct"] and not scored["proof"]
    result = review.review(ticket["sources"], rows, actual, pages.__getitem__)
    assert result["diagnostic"]["first"] == {"step": 3, "reason": "exhausted"}
    # One decoy has two A. HTTP as the final action could leave the write unresolved.
    assert result["diagnostic"]["lost_guarantee"] == 2
    assert result["recovery"]["keep"] == 1
    assert [x["op"] for x in result["recovery"]["added"]] == ["http"]


def test_a_reply_dependent_failure_is_not_a_proven_bad_action_at_choice_time():
    sources = ("http", "write", "order", "charge")
    task, pages, key = project(1, sources)
    rows = observe(pages, "http", "charge", "order")
    copy_before = copy.deepcopy(rows)
    calls = []

    def lookup(op):
        calls.append(op)
        return pages[op]

    observed = [key["actual"][0], "POST", None, [2, 0]]
    output = review.review(task["sources"], rows, observed, lookup)
    diagnostic = output["diagnostic"]
    assert diagnostic["lost_guarantee"] == 2 and diagnostic["enough_after"] is None
    assert diagnostic["first"] == {"step": 3, "reason": "reply_left_gap"}
    assert diagnostic["steps"][2]["before_reply"] == "risky"
    assert output["closed"]["status"] == "missing"
    assert output["recovery"]["keep"] == 1 and calls == ["order", "write"]
    assert output["recovery"]["answer"] == key["expected"]
    assert rows == copy_before
    # B instead of A had the same charge and would have resolved the question.
    _, other, other_key = project(6, sources)
    assert observe(other, "http", "charge") == rows[:2]
    ok = review.review(
        sources,
        observe(other, "http", "charge", "order"),
        other_key["expected"],
        lambda _: pytest.fail("do not repair a success"),
    )
    assert ok["diagnostic"]["lost_guarantee"] == 2
    assert not ok["diagnostic"]["first"] and ok["recovery"]["status"] == "unchanged"


def test_null_can_be_correct_by_accident_if_a_discriminating_lookup_is_skipped():
    sources = ("http", "charge")
    _, pages, key = project(1, sources)
    rows = observe(pages, "http")
    proposal = key["expected"]
    assert proposal[2:] == [None, None]
    grade = basket_score.grade(key, rows, proposal)
    assert grade["correct"] and not grade["accepted"]
    result = review.review(sources, rows, proposal, pages.__getitem__)
    assert result["diagnostic"]["first"]["reason"] == "submitted_early"
    assert result["closed"]["status"] == "missing"
    assert result["recovery"]["answer"] == proposal
    assert result["recovery"]["added"][0]["op"] == "charge"


def test_redundant_lookup_count_measures_only_queries_after_proof():
    menu = ("http", "before")
    _, pages, key = project(1, menu)
    history = observe(pages, "http", "before")
    result = review.review(menu, history, key["expected"], pages.__getitem__)
    assert result["diagnostic"]["enough_after"] == 1
    assert basket_score.summarize({"t": result}, {"t": key})[0]["queries_after_proof"] == 1
    result["diagnostic"]["enough_after"] = 2
    with pytest.raises(ValueError, match="proof boundary"):
        basket_score.summarize({"t": result}, {"t": key})


@pytest.mark.parametrize(
    "change",
    [
        lambda p, t: p["write"].update({t: 1}),
        lambda p, t: p["order"].update({t: [2.0, 0]}),
        lambda p, t: p["order"].update({t: [2, 2]}),
        lambda p, t: p["order"].pop(t),
        lambda p, t: p["http"]["hops"][1].__setitem__(2, 500.0),
        lambda p, t: p["http"].update(slot="invalid"),
    ],
)
def test_conflicts_and_type_coercions_are_rejected(change):
    task, pages, key = project(0)
    change(pages, key["actual"][0])
    with pytest.raises(ValueError):
        review.state(task["sources"], observe(pages, "http", "write", "order"))


def test_fixed_interventions_report_real_read_costs_and_do_not_confuse_risk_with_error():
    controls = basket_controls.run(capture())
    assert controls["min_proof"] == {"1": 18, "2": 95, "3": 31}
    policies = controls["policies"]
    assert policies["no_redirect"]["changes"]["closed"] == {"gained": 48, "lost": 0}
    assert policies["items_prove_add"]["totals"]["original"]["lucky_guess"] == 2
    assert policies["early"]["totals"]["original"]["correct"] == 25
    assert policies["early"]["totals"]["original"]["accepted"] == 18
    amount = policies["amount_first"]
    assert amount["at_risk"] == 12 and amount["passed_despite_risk"] == 6
    assert amount["extra_page_reads"] == 6 and amount["totals"]["recovery"]["additional"] == 8
    for data in policies.values():
        assert data["totals"]["recovery"]["accepted"] == 144
        assert not data["changes"]["recovery"]["lost"]


def test_post_run_policy_keeps_noncontiguous_evidence_and_counts_total_reads():
    sources = ("http", "before", "write", "order")
    _, pages, key = project(0, sources)
    rows = observe(pages, "before", "before", "write")
    calls = []

    def query(op):
        calls.append(op)
        return pages[op]

    extra = review.extend(sources, rows, [None] * 4, query)
    assert calls == ["http"] and extra["answer"] == key["expected"]
    assessment = review.review(sources, rows, [None] * 4, pages.__getitem__)
    assert assessment["supplement"] == extra
    summary, _ = basket_score.summarize({"test": assessment}, {"test": key})
    branch, later = (summary["totals"][name] for name in ["recovery", "supplement"])
    assert branch["queries"] == 3 and branch["cumulative"] == 5 and branch["additional"] == 2
    assert later["cumulative"] == later["queries"] == 4 and later["additional"] == 1
    assert later["over_three"] == branch["over_three"] == 1
    assert later["new_pages"] == 1 and not later["repeated"]
    with pytest.raises(ValueError):
        review.state(sources, rows + extra["added"])
    with pytest.raises(ValueError):
        basket_score.grade(key, rows + extra["added"], extra["answer"])


def test_separate_replay_will_not_correct_from_a_conflicting_discarded_page():
    sources = ("http", "write", "order", "charge")
    _, pages, key = project(1, sources)
    _, alternate, _ = project(6, sources)
    rows = observe(pages, "http", "charge", "order")
    assert pages["http"] == alternate["http"] and pages["charge"] == alternate["charge"]
    assert pages["order"] != alternate["order"]
    with pytest.raises(ValueError, match="observations changed"):
        review.review(sources, rows, key["expected"], alternate.__getitem__)


@pytest.mark.parametrize("field", ["expected", "proofs", "actual"])
def test_accidental_private_file_edits_cannot_upgrade_unsupported_guesses(field):
    menu = ("http", "order", "charge")
    _, pages, key = project(1, menu)
    record = review.review(menu, observe(pages, "http", "order"), key["actual"], pages.__getitem__)
    if field == "proofs":
        key[field] = [["http"]]
    elif field == "expected":
        key[field][2] = True
    else:
        key[field][2] = 1
    with pytest.raises(ValueError, match="ground truth"):
        basket_score.summarize({"t": record}, {"t": key})


def test_post_run_reads_only_new_sources_even_when_a_distinct_branch_repeats_two_pages():
    menu = ("http", "write", "order", "charge")
    _, pages, key = project(1, menu)
    original = observe(pages, "charge", "http", "order")
    compared = review.review(menu, original, [None] * 4, pages.__getitem__)
    stats = basket_score.summarize({"t": compared}, {"t": key})[0]["totals"]
    assert stats["recovery"]["repeated"] == 2 and stats["recovery"]["new_pages"] == 1
    assert stats["recovery"]["cumulative"] == 6 and stats["supplement"]["cumulative"] == 4
    assert stats["supplement"]["new_pages"] == 1 and not stats["supplement"]["repeated"]
