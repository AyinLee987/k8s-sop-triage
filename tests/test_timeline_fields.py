"""The optional field review uses verified archive links without disclosing source text."""

import json
from copy import deepcopy

import pytest
from test_endpoint_port_fields import need, page
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, query
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from scripts import endpoint_progress_replay as trial
from scripts import trajectory_timeline as timeline
from scripts.trajectory_cost import FILES
from triage import trajectory, turn_replay


def _row(raw):
    trace = trajectory.review(raw)
    return {"turns": trace["turns"], "replay": turn_replay.project(raw, trace)}


def test_closed_fields_with_reversed_archive_and_separate_receipts():
    raw = _raw(
        [query(need("{port,protocol}"), err=ITERATE)],
        [page(".port", [8080])],
        [page("{protocol}", [{"protocol": "TCP"}])],
        [page("{protocol,port}", [{"port": 8080, "protocol": "TCP"}])],
    )
    raw["tool_calls"].reverse()
    original = deepcopy(raw)
    frames = trial.project(raw, _row(raw))
    assert raw == original
    assert list(frames) == ["2", "3", "4", "5"]
    assert frames["2"][0]["errors"] == [{"call": 4, "turn": 1, "visible_from": 2}]
    assert frames["2"][0]["pages"] == []
    assert [p["missing"] for p in frames["4"][0]["pages"]] == ["传输协议", "端口号"]
    pages = frames["5"][0]["pages"]
    assert [(p["call"], p["first"]) for p in pages] == [(3, False), (2, False), (1, True)]
    assert pages[-1]["timing"] == [{"call": 4, "label": "之后才发出"}]
    for text in ("8080", "TCP", ".items", "tool_call_id", "jq_expr", "boutique", "Cannot iterate", SECRET):
        assert text not in json.dumps(frames)


@pytest.mark.parametrize("damage", ["turns", "available", "response", "tool", "turn", "visible_from", "call"])
@pytest.mark.parametrize("index", [0, 1])
def test_external_links_must_point_to_verified_events(damage, index):
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    row = _row(raw)
    if damage == "turns":
        row["turns"] += 1
    elif damage == "available":
        row["replay"]["available"] = False
    else:
        row["replay"]["events"][index][damage] = True
    with pytest.raises(ValueError):
        trial.project(raw, row)


def test_build_is_opt_in_and_does_not_depend_on_other_reviews(tmp_path):
    src = tmp_path / FILES[0]
    src.write_text(json.dumps(_raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])), encoding="utf8")
    default = timeline.collect(src)
    assert "progress" not in default and "progress" not in default["runs"][0]
    assert "fieldReview" not in timeline.render(default)
    extended = timeline.collect(src, include_progress=True)
    assert extended["runs"][0]["progress"]["3"][0]["pages"][0]["first"]
    html = timeline.render(extended)
    assert "fieldReview.draw()" in html and "fieldPick" in html and "innerHTML" not in html
    assert all(text not in html for text in ("http://", "https://", "fetch(", "jq_expr", "tool_call_id"))
    del extended["runs"][0]["progress"], extended["progress"]
    assert default == extended
