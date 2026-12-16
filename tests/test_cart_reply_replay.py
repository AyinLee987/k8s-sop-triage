"""Page-local routing evidence in the optional query viewer."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_cart_reply_guards import POD, PRIVATE, _page, _pair, _raw, example
from test_log_stages import page, record
from test_monitor_alignment import example as with_monitor
from test_turn_replay import project

from scripts import trajectory_timeline, turn_replay_repro
from triage import turn_replay


def _timeline(monkeypatch, raw, **kwargs):
    monkeypatch.setattr(trajectory_timeline, "sources", lambda _: [Path("FL01-r1.json")])
    monkeypatch.setattr(trajectory_timeline, "read_response", lambda _: deepcopy(raw))
    data = trajectory_timeline.collect(None, **kwargs)
    return data["runs"][0]


@pytest.mark.parametrize("is_final", [True, False])
def test_current_page_survives_rejected_answer_without_reopening_a_review(monkeypatch, is_final):
    raw = example()
    if not is_final:
        raw["result"] = raw["messages"][-1]["content"] = "answer missing"
    row = _timeline(monkeypatch, raw, include_queries=True)
    page = row["replay"]["events"][0]["cart_reply"]
    assert page["caller"] and len(page["details"]) == 1
    assert "1 笔 GET /cart" in page["summary"]
    assert "shippingservice.GetQuote" in page["details"][0]
    assert "第 1 行" in page["details"][0] and "第 2 行" in page["details"][0]
    assert all(s not in json.dumps(row) for s in (PRIVATE, POD, "rpc error:", "tool_call_id"))
    assert any(f["code"] == "cart_rpc" for f in row["findings"]) == is_final
    capture = with_monitor()
    raw.update({k: capture[k] for k in ("before", "frame", "prompt_version")})
    raw["messages"].insert(0, capture["messages"][0])
    for audit in (False, True):
        plain = _timeline(monkeypatch, raw, include_audit=audit)
        assert "cart_reply" not in plain["replay"]["events"][0]


@pytest.mark.parametrize("kind", ["unpaired", "unrecognized"])
def test_caller_unknown_cannot_suggest_which_service_received_the_request(monkeypatch, kind):
    error, done = _pair(PRIVATE)
    raw = _raw(_page(*([error, done] if kind == "unrecognized" else [done])))
    row = _timeline(monkeypatch, raw, include_queries=True)
    reply = row["replay"]["events"][0]["cart_reply"]
    assert not reply["caller"] and "shippingservice" not in json.dumps(reply)
    assert ("配到" if kind == "unpaired" else "无法定位") in reply["details"][0]


def test_log_retry_and_cart_completion_share_the_arrival_without_overwriting_the_plan():
    params, body = _page(*_pair())
    raw = record(page(20, 0, 0, pod_name=POD), (params, "\n" + body))
    raw["tool_calls"][1]["result"].update(status="success", data=body)
    old, now = project(raw)
    assert old["empty"]["total"] == 20 and "cart_reply" not in old
    assert now["log_plan"]["prior"] == 1 and now["log_reply"]["shown"] == now["cart_reply"]["shown"] == 2
    assert turn_replay_repro.check(raw)["prefix_checks"] == 3
    raw["messages"][3]["content"] = ""
    _, altered = project(raw)
    assert altered["log_plan"] == now["log_plan"]
    assert "cart_reply" not in altered and "log_reply" not in altered


def test_reproducer_catches_a_request_field_learned_from_its_future_response(monkeypatch):
    original = turn_replay.project

    def leak(*args):
        view = original(*args)
        (event,) = view["events"]
        if "cart_reply" in event:
            event["target"] = 99
        return view

    monkeypatch.setattr(turn_replay, "project", leak)
    with pytest.raises(ValueError, match="decision replay"):
        turn_replay_repro.check(example())


@pytest.mark.parametrize("change", ["name", "uppercase", "wrong_echo"])
def test_only_matching_and_attributable_tool_names(change):
    raw = example()
    msg = raw["messages"][1]
    if change == "name":
        del msg["name"]
    elif change == "uppercase":
        msg["name"] = msg["name"].upper()
    else:
        msg["content"] = msg["content"].replace('"tool_name": "fetch_pod_logs"', '"tool_name": "unknown"')
    trace = {"turns": 2, "events": [{"turn": 1, "call": 1, "visible_from": 2, "tool": "fetch_pod_logs"}]}
    assert "cart_reply" not in turn_replay.project(raw, trace)["events"][0]


def test_received_link_is_limited_to_this_page_and_hidden_before_its_return(tmp_path):
    from test_timeline_retry_order import run_page

    raw = example()
    path = tmp_path / "FL06-r1.json"
    path.write_text(json.dumps(raw), encoding="utf8")
    html = trajectory_timeline.render(trajectory_timeline.collect(path, include_queries=True))
    check = """
    const text=n=>[n.textContent,...(n.children||[]).map(text)].join(" ");
    const state=()=>[turn,replay,$("cartPick").children.length,text($("results")),text($("sent"))];
    const arrival=state();
    $("prev").onclick();
    for (const path of ["received/0","received/01","received/2","received/1/","received/%31"]){
      location.hash="#FL06-r1/"+path;
      openRequest();
      if (turn!==1) throw Error("invalid reply jump");
    }
    const prior=state();
    $("after").onclick();
    const opt=$("cartPick").children[1];
    $("cartPick").onchange({target:opt});
    console.log(JSON.stringify([arrival,prior,state()]));
    """
    arrival, prior, menu = run_page(html, check, "#FL06-r1/received/1")
    assert menu == arrival
    assert arrival[:3] == [2, True, 0]
    assert "shippingservice.GetQuote" in arrival[3] and "Unavailable" in arrival[3]
    assert prior[:3] == [1, True, 0]
    assert all("GetQuote" not in text for text in (*prior[3:], arrival[4]))
