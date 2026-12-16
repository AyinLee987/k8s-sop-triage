"""Count paired follow-ups only after verifying each call independently."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import POD
from test_log_funnel import page as positive
from test_log_stages import page, record

from scripts import log_relaxation_followup as c


def pair(*, post=True):
    before = page(total=20, matched=0, excluded=0, filter="null", exclude_filter="null", pod_name=POD)
    after = (
        positive(total=35, matched=35, excluded=0, available=17, limit=10, include=None, exclude=None)
        if post
        else page(total=35, filter=None, exclude_filter=None, pod_name=POD)
    )
    raw = record(before, after)
    for i, (_, data) in enumerate((before, after)):
        raw["tool_calls"][i]["result"]["data"] = data
    if post:
        raw["tool_calls"][-1]["result"]["status"] = "success"
    return raw


@pytest.mark.parametrize("positive_page", [True, False])
def test_bind_by_id_not_order_or_surface_return_status(positive_page):
    raw = pair(post=positive_page)
    raw["tool_calls"].reverse()
    orig = deepcopy(raw)
    data = c.audit(raw)
    assert data["compared"] == 1 and not data["aliases_only"]
    [row] = data["rows"]
    assert (row["prior"], row["call"], row["prior_visible"], row["turn"]) == (2, 1, 2, 2)
    assert row["clock"] == "moving" and not row["other_changes"]
    assert row["fields"] == ["filter", "exclude_filter"] and not row["minimal"]
    assert row["fixed_window"] == [0, 20]
    assert row["actual"]["state"] == ("nonempty" if positive_page else "empty")
    assert row["actual"]["available"] == (17 if positive_page else 0)
    assert row["actual"]["shown"] == (10 if positive_page else 0)
    report = {"runs": {"test": data}, "summary": c.summarize({"test": data})}
    assert report["summary"]["total_changed"] == 1 and report["summary"]["same_absolute"] == 0
    display = c.render(report) + json.dumps(report)
    for marker in (POD, "private", "2026-", "tool_call_id", "null", "-60"):
        assert marker not in display
    assert raw == orig


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ([None, "x"], ["", None], (["exclude_filter"], ["filter"])),
        (["", ""], [None, ""], ([], ["filter"])),
        (["x", "y"], ["y", None], None),
        (["x", "y"], ["x", "y"], ([], [])),
        (["x", "y"], ["x", None], (["exclude_filter"], [])),
        (["null", "null"], ["", ""], (["filter", "exclude_filter"], [])),
    ],
)
def test_omission_does_not_conflate_a_rewrite_or_a_change_in_disabled_spelling(old, new, expected):
    def params(pair):
        return {"filter": pair[0], "exclude_filter": pair[1]}

    assert c._classify(params(old), params(new)) == expected


def test_inactive_spelling_change_alone_is_not_a_removal():
    a = page(filter=None)
    b = page(filter="")
    raw = record(a, b)
    for i, (_, text) in enumerate((a, b)):
        raw["tool_calls"][i]["result"]["data"] = text
    assert c.audit(raw) == {"compared": 1, "aliases_only": [2], "rows": []}


def test_later_archive_conflict_cannot_authorize_a_hit_or_change_the_old_contrast():
    raw = pair()
    [before] = c.audit(raw)["rows"]
    raw["tool_calls"][1]["result"]["data"] += "x"
    [after] = c.audit(raw)["rows"]
    assert after == {**before, "actual": {"state": "unverified"}}
    raw["tool_calls"][0]["result"]["data"] += "x"
    with pytest.raises(ValueError):
        c.audit(raw)


def test_same_batch_cannot_serve_as_its_own_followup():
    raw = pair()
    a, b, d, e, final = raw["messages"]
    a["tool_calls"].extend(d["tool_calls"])
    raw["messages"] = [a, e, b, final]
    assert c.audit(raw) == {"compared": 0, "aliases_only": [], "rows": []}
