"""Only a page-local caller observation, outside the anonymous trace and edit protocol."""

import json
from copy import deepcopy

import pytest
from test_cart_rpc_rejection import CART, CONVERT, PRIVATE, QUOTE, _pair, _raw
from test_timeline_retry_order import run_page
from test_visible_failures import REQ, STAMP, logs

from scripts import trajectory_review, trajectory_timeline
from triage import cart_rpc_review, trajectory, visible_failures
from triage.reviewer import packet


def example(reason, req):
    return tuple({**line, REQ: req} for line in _pair(reason))


def _view(raw):
    return cart_rpc_review.inspect(raw, trajectory.review(raw))


@pytest.mark.parametrize(
    "reason,rpc",
    [
        (CART, "cartservice.GetCart"),
        (QUOTE, "shippingservice.GetQuote"),
        (CONVERT, "currencyservice.Convert"),
        (QUOTE + ": " + CONVERT, "shippingservice.GetQuote"),
    ],
)
def test_error_and_completion_with_source_lines_and_no_raw_content(reason, rpc):
    error, done = _pair(reason)
    raw = _raw(logs("unrelated", error, done, omitted=21))
    snapshot = deepcopy(raw)
    trace = trajectory.review(raw)
    base = visible_failures.page_facts(raw, trace)
    note = _view(raw)
    assert note == {
        "version": 1,
        "pages": [
            {
                "call": 1,
                "visible_from": 2,
                "shown": 3,
                "omitted": 21,
                "groups": [
                    {
                        "state": "caller",
                        "rpc": rpc,
                        "code": "Unavailable",
                        "count": 1,
                        "error_line": 2,
                        "completion_line": 3,
                    }
                ],
            }
        ],
    }
    text = cart_rpc_review.markdown(note)
    assert "第 2 行错误记录与第 3 行完成记录" in text and rpc in text
    assert "21 行未展示" in text
    for value in (PRIVATE, "private-browser", "internal-call-", STAMP):
        assert value not in text + json.dumps(note)
    assert rpc not in json.dumps(packet(trace, "ticket"))
    assert raw == snapshot and base == visible_failures.page_facts(raw, trace)


def test_per_page_unique_requests_and_one_witness_per_site_and_code():
    a = example(QUOTE, "first")
    b = example(QUOTE, "second")
    c = example(CONVERT, "third")
    d = example(QUOTE.replace("Unavailable", "Unimplemented"), "fourth")
    e = example(PRIVATE, "fifth")
    f = example(CART, "sixth")
    raw = _raw(logs(*a, *b, *a, *c, *d, *e, f[1]), logs(*b))
    raw["tool_calls"].reverse()
    first, second = _view(raw)["pages"]
    assert [(p["call"], p["visible_from"]) for p in (first, second)] == [(2, 2), (1, 3)]
    assert [(g["state"], g["count"], g["completion_line"]) for g in first["groups"]] == [
        ("caller", 2, 2),
        ("caller", 1, 8),
        ("caller", 1, 10),
        ("unrecognized", 1, 12),
        ("unpaired", 1, 13),
    ]
    assert first["groups"][2]["code"] == "Unimplemented"
    assert "rpc" not in first["groups"][3] and "error_line" not in first["groups"][4]
    assert second["groups"][0]["count"] == 1


def test_unknown_position_is_distinct_from_an_unknown_wrapper():
    a = example(CART, "first")
    b = example("unexpected", "second")
    raw = _raw(logs(*reversed(a), *b))
    groups = _view(raw)["pages"][0]["groups"]
    assert groups == [
        {"state": "unpaired", "count": 1, "completion_line": 1},
        {"state": "unrecognized", "count": 1, "completion_line": 4, "error_line": 3},
    ]


def test_mismatched_or_nonfinal_trace_is_never_reused():
    raw = _raw(logs(*_pair()))
    trace = trajectory.review(raw)
    for broken in (trace | {"turns": 99}, trace | {"state": "abstain"}, trace | {"events": []}):
        assert not cart_rpc_review.inspect(raw, broken)
    raw["messages"][-1]["content"] = raw["result"] = "invalid"
    assert not cart_rpc_review.inspect(raw, trace)


def test_command_line_summary_is_private_and_does_not_change_a_packet(tmp_path):
    src = tmp_path / "FL02-r1.json"
    raw = _raw(logs(*_pair()))
    src.write_text(json.dumps(raw), encoding="utf8")
    directory = tmp_path / "out"
    summary = trajectory_review.prepare(src, directory)
    assert summary["cart_rpc_notes"] == 1
    local = directory / "local"
    (packet_path,) = (directory / "packets").iterdir()
    assert json.loads(packet_path.read_bytes()) == packet(trajectory.review(raw), packet_path.stem)
    assert _view(raw) == json.loads((local / packet_path.stem / "cart_rpc.json").read_bytes())
    text = (local / "cart_rpc.md").read_text(encoding="utf8")
    assert "shippingservice.GetQuote" in text and PRIVATE not in text and "不能加总" in text


@pytest.mark.parametrize("queries", [False, True])
def test_link_opens_the_named_cart_call_and_keeps_replay_independent(tmp_path, queries):
    raw = _raw(logs(*_pair()), logs(_pair()[1]))
    src = tmp_path / "FL02-r1.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    data = trajectory_timeline.collect(src, include_queries=queries)
    (entry,) = data["runs"]
    assert "cart_rpc" not in json.dumps(entry["replay"])
    assert PRIVATE not in json.dumps(data)
    script = """
      const first=[run.name,turn,issue.code,issue.calls[0],replay,focused];
      const old=issue;
      for(const h of ["cart/1/","cart/0","cart/02","cart/3","cart","cart/%31"]){
          location.hash="#FL02-r1/"+h;openRequest();
          if(issue!==old) throw Error("unexpected cart link");
      }
      const details=$("compare").children[0].children[1].textContent;
      $("during").onclick();
      console.log(JSON.stringify([first,details,$("compare").children.length]));
    """
    first, detail, visible = run_page(trajectory_timeline.render(data), script, "#FL02-r1/cart/2")
    assert first == ["FL02-r1", 3, "cart_rpc", 2, False, False]
    assert "只有 500" in detail and "GetQuote" not in detail
    assert visible == 0
