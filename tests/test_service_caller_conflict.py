"""A page-local cart caller is not necessarily still usable for the next Service lookup."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page, _raw
from test_cart_rpc_rejection import CART, CONVERT, QUOTE
from test_cart_rpc_review import example
from test_cart_source_conflict import start
from test_service_projection_review import sample
from test_timeline_retry_order import run_page
from test_visible_failures import CODE, STAMP

from scripts import service_projection_review, trajectory_timeline, turn_replay_repro
from scripts.trajectory_cost import FILES
from triage import trajectory, turn_replay


def sample_conflict(
    reason=QUOTE, service="shippingservice", change="late", bad_first=False, reverse=False, second=True
):
    text = reason.replace("Unavailable", "Unimplemented")
    a, b = (example(text, name) for name in ("private-a", "private-b"))
    done = a[1]
    other = {
        "same": done,
        "late": start(done, timestamp=STAMP + "041000001Z"),
        "code": {**done, CODE: 200},
        "session": start(done, session="other"),
    }[change]
    page, control = _page(*a, *(b if second else ())), _page(other)
    raw = _raw(control, page) if bad_first else _raw(page, control)
    service_request = sample(service)
    raw["messages"][-1:-1] = service_request["messages"][2:4]
    raw["tool_calls"].append(service_request["tool_calls"][-1])
    if reverse:
        raw["tool_calls"].reverse()
    return raw


def compare(raw):
    snapshot = deepcopy(raw)
    result = turn_replay.project(raw, trajectory.review(raw))
    assert result["available"]
    events = result["events"]
    config = next(e["service_reply"] for e in events if "service_reply" in e)
    for include in (False, True):
        (audit,) = service_projection_review.audit(raw, review_fields=include)
        assert audit["differences"] == config["differences"]
    assert snapshot == raw
    assert "private" not in json.dumps(config)
    return events, config["differences"][0]["prior_cart_calls"]


@pytest.mark.parametrize(
    "reason,service", [(QUOTE, "shippingservice"), (CART, "cartservice"), (CONVERT, "currencyservice")]
)
@pytest.mark.parametrize("change", ["same", "late", "code", "session"])
@pytest.mark.parametrize("bad_first", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("second", [False, True])
def test_previously_visible_conflict_only_withdraws_the_affected_witness(
    reason, service, change, bad_first, reverse, second
):
    raw = sample_conflict(reason, service, change, bad_first, reverse, second)
    events, links = compare(raw)
    index = int(bad_first)
    event = events[2 - index if reverse else index]
    (group,) = event["cart_reply"]["groups"]
    assert group["completion_line"] == 2 and group["count"] == 1 + second
    if change != "same" and not second:
        assert links == []
        return
    (link,) = links
    expected = {"call": event["call"], "rpc": group["rpc"], "code": "Unimplemented", "visible_from": index + 2}
    if change != "same":
        expected.update(error_line=3, completion_line=4)
    assert link == expected


@pytest.mark.parametrize("when", ["parallel", "before_return", "after_return", "delayed"])
def test_no_retroactive_withdrawal_when_conflict_arrives_after_issuance(when):
    raw = sample_conflict(second=False, reverse=True)
    read, result, request, conflict, query, reply, final = raw["messages"]
    if when == "parallel":
        request["tool_calls"].extend(query["tool_calls"])
        raw["messages"] = [read, result, request, conflict, reply, final]
    elif when == "before_return":
        raw["messages"] = [read, result, query, request, conflict, reply, final]
    elif when == "delayed":
        raw["messages"] = [read, result, request, query, conflict, reply, final]
    else:
        raw["messages"] = [read, result, query, reply, request, conflict, final]
    _, links = compare(raw)
    assert links == [{"call": 3, "visible_from": 2, "rpc": "shippingservice.GetQuote", "code": "Unimplemented"}]
    assert turn_replay_repro.check(raw)["prefix_checks"] >= 3


def test_malformed_future_request_cannot_cancel_a_prior_service_reference():
    raw = sample_conflict(second=False, reverse=True)
    read, result, request, conflict, query, reply, final = raw["messages"]
    request["tool_calls"][0]["type"] = "unrecognized"
    raw["messages"] = [read, result, query, reply, request, conflict, final]
    result = turn_replay.project(raw, trajectory.review(raw))
    assert result["events"][0]["service_reply"]["differences"][0]["prior_cart_calls"][0]["call"] == 3


def test_when_the_first_pair_fails_the_service_card_cites_the_survivor(tmp_path):
    src = tmp_path / FILES[0]
    src.write_text(json.dumps(sample_conflict()), encoding="utf8")
    data = trajectory_timeline.collect(src, include_queries=True)
    html = trajectory_timeline.render(data)
    assert "private-a" not in html and "private-b" not in html
    check = """
const service=run.replay.events[2], box=new Element();
serviceProjection(box,service);
const line=box.children[0].children.find(el=>el.tagName==="div"||el.children.length>3);
console.log(JSON.stringify({texts:line.children.map(e=>e.textContent)}));
"""
    result = run_page(html, check)
    assert any("第 3、4 行的 shippingservice.GetQuote" in t for t in result["texts"] if t)
    assert "回看当时的原页 · #1" in result["texts"]
