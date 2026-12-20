"""Check saved answers and their later evidence without running any recorded expression."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _END, _time
from test_decision_ports import _selector
from test_drift_metadata_rows import _ROW, _origin, _page
from test_drift_prefix_logs import _later
from test_drift_revision_notes import _other
from test_log_end_time import _ERROR
from test_tool_localization_query import _raw

from scripts import incident_drift as subject
from scripts import incident_drift_audit as audit
from scripts import review_queue


def _history(*batches):
    raw = _raw(*batches)
    for call in raw["tool_calls"]:
        saved = call["result"]
        if call["tool_name"] == "fetch_pod_logs" and saved["status"] == "error":
            saved.update(error=_ERROR, data="")
    raw["tool_calls"].reverse()
    return raw


def _links(raw):
    before = deepcopy(raw)
    entry = review_queue.local_entry(raw)
    rows = subject.first_tools(raw, entry)
    old = review_queue.first_visible(entry)
    assert subject._addition(rows, entry, old)
    sources = subject._sources(rows, entry, old)
    pages = subject._links(raw, sources)
    audit._prefix_check(raw["messages"], sources, pages)
    assert raw == before
    assert not any(s in json.dumps(pages) for s in ("private-", "7654321", "tool_call_id", "other text"))
    return pages, audit._counts(sources, pages)


def test_siblings_share_later_evidence_without_duplication_or_replacing_first_attempts():
    raw = _history([_origin(), _origin()], [_other(), _other()], [_page([_ROW])], [_page([_ROW])])
    raw["messages"][6:8] = reversed(raw["messages"][6:8])
    pages, stats = _links(raw)
    assert stats["pages"] == 3 and stats["links"] == 6
    assert stats["meta_attempt"] == stats["meta_other_nonempty"] == stats["meta_value_later"] == 2
    assert [(p["issued"], p["archive"], p["prior_issued"]) for p in pages] == [
        (3, 4, 1),
        (3, 4, 2),
        (4, 3, 1),
        (4, 3, 2),
        (5, 2, 1),
        (5, 2, 2),
    ]


def test_other_projection_and_changed_scope_cannot_claim_nonempty_target():
    changed = _selector(_page([_ROW]), "label_selector", "app=other", "app=other")
    raw = _history([_origin()], [_other()], [changed])
    pages, stats = _links(raw)
    assert len(pages) == 1 and pages[0]["other_verified"]
    assert stats["meta_value"] == 0


def test_only_the_request_is_certain_if_an_unrelated_projection_has_inconsistent_rows():
    page = _other()
    saved = page["result"]
    result = json.loads(saved["data"])
    result["results"][0] = {"unexpected": "secret"}
    saved["data"] = json.dumps(result)
    pages, stats = _links(_history([_origin()], [page]))
    assert not pages[0]["other_verified"]
    assert stats["meta_other_path"] == 1 and stats["meta_other_nonempty"] == 0


def test_neither_parallel_nor_preceding_value_counts_as_later():
    pages, stats = _links(_history([_page([_ROW])], [_origin(), _page([_ROW])]))
    assert not pages and not stats["represented"]


def test_same_page_can_match_one_filter_and_have_no_other_filter():
    pages, stats = _links(_history([_time(), _time({**_END, "filter": None})], [_later()]))
    assert len(pages) == 2 and stats["pages"] == 1 and stats["log_rows"] == 2
    assert stats["log_hits"] == stats["log_no_condition"] == 1
    assert pages[0]["hits"] == 1 and "hits" not in pages[1]


def test_first_text_hit_is_not_backdated_to_the_first_nonempty_page():
    miss = _later(filter=None)
    miss["result"]["data"] = miss["result"]["data"].replace("other text", "other value")
    pages, stats = _links(_history([_time({**_END, "filter": "other text"})], [miss], [_later()]))
    assert [p["visible_from"] for p in pages] == [3, 4]
    assert stats["log_miss"] == stats["log_hits"] == 1
    assert pages[0]["hits"] == 0 and pages[1]["hits"] == 1


@pytest.mark.parametrize("damage", ["no_data", "competing", "changed", "identity"])
def test_contradictory_later_archive_cannot_supply_a_link(damage):
    raw = _history([_time()], [_later()])
    entry = review_queue.local_entry(raw)
    rows = subject.first_tools(raw, entry)
    saved = raw["tool_calls"][0]["result"]
    if damage == "no_data":
        saved["status"] = "no_data"
    elif damage == "competing":
        saved["content"] = "private-channel"
    elif damage == "changed":
        saved["data"] += "altered"
    else:
        saved["tool_call_id"] = "unrelated"
    with pytest.raises(ValueError):
        subject._links(raw, rows)
