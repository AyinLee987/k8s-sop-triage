"""At dispatch expose a fixed warning only. Derive retry advice from the current reply alone."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion_retry import sample
from test_cart_reply_guards import _events, _raw
from test_monitor_alignment import example as monitored
from test_timeline_retry_order import run_page

from scripts import trajectory_timeline, turn_replay_repro
from triage import cart_exclusion_retry, trajectory, turn_replay


def test_a_conflicting_tool_name_withholds_the_whole_replay():
    raw = _raw(sample())
    raw["messages"][1]["name"] = "fetch_skill"
    assert turn_replay.project(raw, trajectory.review(raw)) == {"available": False}


def test_only_the_visible_reply_supplies_a_preview():
    args, text = sample()
    raw = _raw((args, text))
    raw["messages"].insert(1, {"role": "assistant", "content": "waiting"})
    (event,) = _events(raw)
    assert event["turn"] == 1 and event["visible_from"] == 3
    assert event["cart_exclusion"] is True and event["cart_retry"] == cart_exclusion_retry.plan(args, text)
    assert "cart_retry" in turn_replay_repro._RESULT_FIELDS
    assert "cart_exclusion" not in turn_replay_repro._RESULT_FIELDS
    assert turn_replay_repro.check(raw)["prefix_checks"] == 3
    raw["tool_calls"][0]["result"].update(data="invalid", status="error")
    raw["messages"][-1]["content"] = raw["result"] = "invalid"
    assert _events(raw) == [event]


@pytest.mark.parametrize(
    "changes",
    [
        {"name": None},
        {"status": "no_data"},
        {"error": "failure"},
        {"return_code": 1},
        {"content": "unverified"},
        {"content": ""},
    ],
)
def test_untrusted_body_does_not_withdraw_a_request_warning_or_gain_a_preview(changes):
    raw = _raw(sample())
    raw["messages"][1].update(changes)
    (event,) = _events(raw)
    assert event["cart_exclusion"] and "cart_retry" not in event


@pytest.mark.parametrize(
    "changes,warning",
    [
        ({"removed": 0}, True),
        ({"exclude": "shipping"}, False),
        ({"exclude": "health"}, False),
        ({"exclude": "p.ng"}, False),
        ({"exclude": "ping|^probe"}, False),
    ],
)
def test_only_supported_ping_overlap_and_real_exclusion_qualify(changes, warning):
    (event,) = _events(_raw(sample(**changes)))
    assert event.get("cart_exclusion", False) == warning and "cart_retry" not in event


def _timeline(tmp_path, **kwargs):
    path = tmp_path / "FL02-r1.json"
    raw = _raw(sample(**kwargs), sample(removed=0))
    monitor = monitored([])
    raw.update({k: monitor[k] for k in ("before", "frame", "prompt_version")})
    raw["messages"].insert(0, monitor["messages"][0])
    raw["tool_calls"].reverse()
    path.write_text(json.dumps(raw), encoding="utf8")
    return path


@pytest.mark.parametrize("audit", [True, False])
def test_optional_export_changes_neither_findings_nor_the_plain_projection(tmp_path, audit):
    path = _timeline(tmp_path)
    basic = trajectory_timeline.collect(path, include_audit=audit)
    assert not any(name in json.dumps(basic) for name in ("cart_exclusion", "cart_retry"))
    rich = trajectory_timeline.collect(path, include_audit=audit, include_queries=True)
    (run,) = rich["runs"]
    later, first = run["replay"]["events"]
    assert first["cart_exclusion"] and later["cart_exclusion"]
    assert first["cart_retry"]["preview"] and "cart_retry" not in later
    assert all("cart_retry" not in f["code"] for f in run["findings"])
    for private in (
        "health",
        "PiNg",
        "synthetic-",
        "private-browser",
        "rpc error",
        "request complete",
        "http.req",
    ):
        assert private not in json.dumps(rich)


@pytest.mark.parametrize("limit,preview", [(2, False), (3, True)])
def test_named_links_and_back_navigation_never_render_a_future_reply(tmp_path, limit, preview):
    data = trajectory_timeline.collect(_timeline(tmp_path, limit=limit), include_queries=True)
    selected = deepcopy(data)
    script = r"""
    const text=e=>typeof e==="string"?e:[e.textContent||"",...e.children.map(text)].join("");
    const initial=[turn,text($("sent")),text($("results"))];
    for(const path of ["exclude/02","exclude/3","exclude/1/","exclude/%31","exclude/0"]){
        location.hash="#FL02-r1/"+path;openRequest();
        if(turn!==1) throw Error("invalid link");
    }
    $("forward").onclick();
    const box=$("results").children[0].children.at(-1);
    const result=[turn,text(box),text($("sent"))];
    box.children.at(-1).onclick();
    const prior=[turn,text($("sent")),$("returnPlan").hidden];
    $("returnPlan").onclick();
    const back=[turn,document.activeElement["data-call"],$("returnPlan").hidden];
    console.log(JSON.stringify([initial,result,prior,back]));
    """
    first, returned, prior, back = run_page(trajectory_timeline.render(data), script, "#FL02-r1/exclude/2")
    assert first[0] == 1 and "匹配 shipping" in first[1] and "排除条件删去" not in first[1] + first[2]
    assert returned[0] == 2 and "删去 2 行" in returned[1] and "匹配 shipping" in returned[2]
    assert (r"\bping\b" in returned[1]) == preview
    assert ("仅复核" in returned[1]) != preview
    assert prior == [1, first[1], False] and back == [2, "2", True]
    assert data == selected
