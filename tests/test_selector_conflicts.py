"""Synthetic Service observations at the decision where each reply becomes visible."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange, sequence
from test_service_projection_guards import base

from scripts import endpoint_overlap_review, service_projection_review
from triage import trajectory, turn_replay

SHIP, PAY, CART = "shippingservice", "paymentservice", "cartservice"
FIELD = "selector_conflicts"


def _service(cid, mapping):
    params, data = base()
    data["results"] = [{"name": name, "selector": {"app": app}} for name, app in mapping.items()]
    data.update(matches_found=len(mapping), total_items_processed=len(mapping))
    return _exchange(params, data, cid)


def conflict(order="prior", *, app=SHIP):
    """Calls 2 and 4 read shipping's selector. Call 3 observes the shared targets."""
    raw = sequence()
    first, a, old, b, slices, c, final = raw["messages"]
    new, d, saved = _service("private-recheck", {SHIP: app})
    raw["tool_calls"].append(saved)
    wait = {"role": "assistant", "content": "waiting"}
    if order == "same_decision":
        slices["tool_calls"].extend(new["tool_calls"])
        tail = [old, b, slices, c, d]
    elif order == "together":
        old["tool_calls"].extend(new["tool_calls"] + slices["tool_calls"])
        tail = [old, c, d, b]
    else:
        tail = {
            "prior": [old, b, new, d, slices, c],
            "reversed": [new, d, old, b, slices, c],
            "later": [old, b, slices, c, new, d],
            "while_pending": [old, b, slices, new, d, wait, c],
            "delayed": [old, new, d, wait, b, slices, c],
        }[order]
    raw["messages"] = [first, a, *tail, final]
    return raw


def _pages(raw):
    view = turn_replay.project(raw, trajectory.review(raw))
    assert view["available"]
    return {
        event["call"]: event[key]
        for event in view["events"]
        for key in ("service_reply", "overlap_reply")
        if key in event
    }


def _both(raw):
    before = deepcopy(raw)
    pages = _pages(raw)
    rows = service_projection_review.audit(raw) + endpoint_overlap_review.audit(raw)
    assert {row["call"] for row in rows} == pages.keys()
    for row in rows:
        page = pages[row["call"]]
        assert (FIELD in row) == (FIELD in page) and row.get(FIELD) == page.get(FIELD)
    assert raw == before
    output = json.dumps([rows, pages], allow_nan=False)
    for private in ("private-", "slice-query", "fixture-member", "192.0.2.", "targetRef", ".spec.selector"):
        assert private not in output
    return pages


def _group(service, *values):
    return {
        "service": service,
        "observations": [
            {"call": call, "visible_from": visible, "selected_app": app} for call, visible, app in values
        ],
    }


@pytest.mark.parametrize(
    "order,old,new,expected_pages",
    [
        ("prior", 3, 4, {3, 4}),
        ("reversed", 4, 3, {2, 3}),
        ("later", 3, 5, {4}),
        ("same_decision", 3, 4, {3, 4}),
        ("together", 3, 3, {2, 3, 4}),
        ("while_pending", 3, 5, {3, 4}),
        ("delayed", 5, 4, {2, 3}),
    ],
)
def test_only_already_visible_values_count_including_replies_at_the_same_decision(
    order, old, new, expected_pages
):
    pages = _both(conflict(order))
    assert set(pages) == {2, 3, 4}
    assert {n for n, page in pages.items() if FIELD in page} == expected_pages
    observations = sorted([(2, old, PAY), (4, new, SHIP)], key=lambda x: (x[1], x[0]))
    for number in expected_pages:
        assert pages[number][FIELD] == [_group(SHIP, *observations)]
    assert FIELD not in pages[3]["pairs"][0]
    if order == "prior":
        assert pages[3]["pairs"] == _pages(sequence())[3]["pairs"]
        assert pages[4]["differences"] == []


@pytest.mark.parametrize("order", ["prior", "together", "delayed"])
def test_agreement_on_a_nonstandard_selector_is_not_a_conflict(order):
    assert all(FIELD not in page for page in _both(conflict(order, app=PAY)).values())


def test_all_related_observations_survive_but_unrelated_service_conflicts_stay_local():
    raw = conflict()
    messages = raw["messages"]
    for index, mapping in [(2, {SHIP: PAY, PAY: CART, CART: PAY}), (4, {SHIP: SHIP, PAY: PAY, CART: CART})]:
        req, msg, saved = _service(f"private-{index}", mapping)
        messages[index : index + 2] = [req, msg]
        raw["tool_calls"][index - 1] = saved
    req, msg, saved = _service("private-repeat", {SHIP: PAY})
    messages[6:6] = [req, msg]
    raw["tool_calls"].append(saved)
    pages = _both(raw)
    cart = _group(CART, (2, 3, PAY), (4, 4, CART))
    payment = _group(PAY, (2, 3, CART), (4, 4, PAY))
    shipping = [(2, 3, PAY), (4, 4, SHIP)]
    assert FIELD not in pages[2]
    assert pages[4][FIELD] == [cart, payment, _group(SHIP, *shipping)]
    repeated = _group(SHIP, *shipping, (5, 5, PAY))
    assert pages[5][FIELD] == [repeated]
    assert pages[3][FIELD] == [payment, repeated]


@pytest.mark.parametrize("call", [2, 4])
def test_conflicting_archive_cannot_supply_offline_evidence_or_rewrite_the_dialogue(call):
    raw = conflict()
    original = _pages(raw)
    assert FIELD in original[3]
    result = raw["tool_calls"][call - 1]["result"]
    data = json.loads(result["data"])
    data["results"][0]["selector"]["app"] = CART
    result["data"] = json.dumps(data)
    assert _pages(raw) == original
    rows = service_projection_review.audit(raw) + endpoint_overlap_review.audit(raw)
    assert any(row["call"] == 3 and row["pairs"] for row in rows)
    assert all(FIELD not in row for row in rows)


@pytest.mark.parametrize("index", [3, 5])
def test_unverified_visible_selector_never_contributes(index):
    raw = conflict()
    message = raw["messages"][index]
    message["content"] = message["content"].replace("boutique", "elsewhere", 1)
    assert all(FIELD not in page for page in _pages(raw).values())
    assert all(
        FIELD not in row for row in service_projection_review.audit(raw) + endpoint_overlap_review.audit(raw)
    )


@pytest.mark.parametrize("coach", [False, True])
def test_only_the_query_walkthrough_embeds_conflicts_and_navigation(tmp_path, coach):
    from scripts import trajectory_cost
    from scripts import trajectory_timeline as timeline

    src = tmp_path / trajectory_cost.FILES[0]
    src.write_text(json.dumps(conflict()), encoding="utf8")
    for queries in (False, True):
        data = timeline.collect(src, include_queries=queries, include_coach=coach)
        page = timeline.render(data)
        assert (FIELD in page) is queries
        assert page.count("function selectorConflicts(") == int(queries)
        assert page.count("  selectorConflicts(box,e,page);") == 2 * int(queries)
        assert ("选择器有冲突" in page) is queries
        assert "/*SELECTOR_" not in page and "innerHTML" not in page
        assert not any(name in page for name in ("private-", "slice-query", "fixture-member", "192.0.2."))
    src.write_text(json.dumps(conflict(app=PAY)), encoding="utf8")
    plain = timeline.render(timeline.collect(src, include_queries=True, include_coach=coach))
    assert FIELD not in plain and "selectorConflicts" not in plain


@pytest.mark.parametrize(
    "order", ["prior", "reversed", "later", "same_decision", "together", "while_pending", "delayed"]
)
def test_replacing_the_future_does_not_change_selector_evidence(order):
    from scripts import turn_replay_repro

    raw = conflict(order)
    raw["tool_calls"].reverse()
    assert turn_replay_repro.check(raw)["prefix_checks"] >= 3
