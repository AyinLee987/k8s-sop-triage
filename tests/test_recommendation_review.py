"""A synthetic two-service timing exercise with version and page provenance."""

import copy
import json

import pytest
from test_catalog_scope import POD
from test_log_coverage import page
from test_product_route_review import FRONT, make
from test_recommendation_match import A, B, C, _list, _triplet

from scripts.trajectory_review import prepare
from triage import recommendation_delay as delay
from triage import recommendation_review as replay
from triage.trajectory import review


def scene():
    raw = make()
    raw["messages"][-1]["content"] = raw["result"] = json.dumps(
        {"root_causes": [], "not_causes": [], "unexplained": []}
    )
    front = []
    for index, sku in enumerate((A, B)):
        rows = _triplet(f"private-{index}", sku, 200_000_000)
        rows[-1].update({"timestamp": "2025-01-01T00:00:00.800Z", "http.resp.took_ms": 600})
        front.extend(rows)
    listings = [_list(f"1735689600.{tail}", C) for tail in ("000", "350", "370", "950")]
    for i, pod, rows in ((2, POD, listings), (4, FRONT, map(json.dumps, front))):
        params, response = page(*(pod + "/server: " + row for row in rows), pod_name=pod, omitted=23)
        raw["messages"][i]["tool_calls"][0]["function"]["arguments"] = json.dumps(params)
        raw["messages"][i + 1]["content"] = response
    raw["messages"].insert(-1, {"role": "assistant", "content": "not yet the report"})
    return raw


def run(raw):
    return replay.inspect(raw, review(raw))


def test_conditional_bounds_are_independent_of_the_report_and_tool_metadata_order(tmp_path):
    raw = scene()
    raw["tool_calls"].reverse()
    original = copy.deepcopy(raw)
    result = run(raw)
    assert result["report_turn"] == 5
    assert result["image_table"] == {"call": 3, "visible_from": 2}
    (row,) = result["pairs"]
    assert row["context_from"] == 4 and row["frontend"]["call"] == 1
    assert row["recommendation"]["call"] == 2
    assert row["product_pages"] == 2 and row["frontend"]["omitted"] == 23
    assert row["bounds"]["joint"][0]["min_pages"] == [2, 1, 0]
    assert row["bounds"]["joint"][1]["min_pages"] == [0, 0, 0]
    assert raw == original
    src, dest = tmp_path / "FL04-r2.json", tmp_path / "out"
    src.write_text(json.dumps(raw), encoding="utf8")
    prepare(src, dest)
    summary = (dest / "local/recommendation.md").read_text(encoding="utf8")
    assert "第 4 轮起" in summary and "各格分别" in summary
    for value in (FRONT, POD, "private-", "2025-01-01", "1735689600", A, B, C):
        assert value not in json.dumps(result) + summary
    task = next((dest / "packets").glob("*.json")).read_text(encoding="utf8")
    assert "threshold_ms" not in task and "min_pages" not in task


@pytest.mark.parametrize(
    "problem", ["wrong_version", "other_pod", "prefix", "footer", "source", "window", "duplicate"]
)
def test_wrong_or_ambiguous_sources_do_not_supply_a_measurement(problem):
    raw = scene()
    items = raw["messages"]
    if problem == "wrong_version":
        items[1]["content"] = items[1]["content"].replace("v0.10.3", "v0.99.0")
    if problem == "other_pod":
        items[1]["content"] = items[1]["content"].replace(FRONT, FRONT + "x")
    if problem == "prefix":
        items[3]["content"] = items[3]["content"].replace(POD + "/server", "elsewhere/server")
    if problem == "footer":
        items[3]["content"] = items[3]["content"].replace("23 omitted", "25 omitted")
    if problem == "source":
        items[3]["content"] = items[3]["content"].replace('{"timestamp":', '{"namespace":"other","timestamp":')
    if problem == "window":
        args = items[4]["tool_calls"][0]["function"]
        args["arguments"] = json.dumps({**json.loads(args["arguments"]), "start_time": "2026-01-01T00:00:00Z"})
    if problem == "duplicate":
        items[5]["content"] = items[5]["content"].replace(
            '{"http.req.id"', '{"message":"request error","http.req.id"'
        )
    assert not run(raw)


def test_work_limit_is_not_a_zero_or_infeasibility_proof(monkeypatch):
    monkeypatch.setattr(delay, "_LIMIT", 1)
    assert run(scene()) is None
    with pytest.raises(delay.WorkLimit):
        delay.bound([(0, 1, 2, A)] * 97, [(0, ()), (2, ())], skew_ns=0, threshold_ns=1, max_missing=2)


def _change_params(raw, i, **changes):
    args = raw["messages"][i]["tool_calls"][0]["function"]
    args["arguments"] = json.dumps({**json.loads(args["arguments"]), **changes})


@pytest.mark.parametrize(
    ("i", "start", "end"),
    [
        (2, "null", None),
        (2, "2026-01-01T00:00:00Z", "2024-01-01T00:00:00Z"),
        (2, "2025-01-01T00:00:00.000000001Z", None),
        (2, -60, "2025-01-01T00:00:00.949999999Z"),
        (4, "2025-01-01T00:00:00.700Z", None),
    ],
)
def test_all_used_events_must_fit_declared_window(i, start, end):
    raw = scene()
    _change_params(raw, i, start_time=start, end_time=end)
    assert not run(raw)


def _header(raw, *lines):
    reply = raw["messages"][3]
    reply["content"] = reply["content"].replace("- Pod:", "\n".join([*lines, "- Pod:"]))


def test_aligned_echo_can_anchor_relative_times():
    raw = scene()
    echo = "- Log time range: -60 (UTC) to now (UTC)"
    _header(raw, echo, "- Query executed at: 2025-01-01T00:01:00Z (UTC)")
    assert run(raw)
    late = copy.deepcopy(raw)
    reply = late["messages"][3]
    reply["content"] = reply["content"].replace("00:01:00Z", "00:01:00.000000001Z")
    assert not run(late)
    _header(raw, echo)
    assert not run(raw)


def test_absolute_echo_agrees_by_instant_but_not_after_small_change():
    raw = scene()
    _change_params(raw, 2, start_time="2025-01-01T08:00:00+08:00", end_time="2025-01-01T00:00:00.950Z")
    _header(raw, "- Log time range: 2025-01-01T00:00:00Z (UTC) to 2025-01-01T00:00:00.95Z (UTC) (0.95s)")
    assert run(raw)
    _change_params(raw, 2, end_time="2025-01-01T00:00:00.951Z")
    assert not run(raw)


def test_linked_table_allows_only_omitted_null_selectors_and_its_own_metadata():
    raw = scene()
    reply = raw["messages"][1]
    params = raw["messages"][0]["tool_calls"][0]["function"]["arguments"]
    meta = {"tool_call_id": reply["tool_call_id"], "tool_name": "kubernetes_tabular_query"}
    reply["content"] = (
        f"Params used for the tool call: {params}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={json.dumps(meta)}\n{reply['content']}"
    )
    _change_params(raw, 0, label_selector=None)
    assert run(raw)
    for target in (raw["tool_calls"][0], raw["tool_calls"][0]["result"]):
        target["error"] = "stale data"
        assert not run(raw)
        del target["error"]
    _change_params(raw, 0, label_selector="app=another")
    assert not run(raw)
    _change_params(raw, 0, label_selector=None)
    reply["content"] = reply["content"].replace(json.dumps(meta), json.dumps(dict(meta, tool_call_id="other")))
    assert not run(raw)


def test_trace_for_an_earlier_turn_cannot_use_future_logs():
    raw = scene()
    assert replay.inspect(raw, dict(review(raw), turns=2)) is None


def test_state_limit_also_abstains(monkeypatch):
    monkeypatch.setattr(delay, "_MAX_STATES", 1)
    assert run(scene()) is None
