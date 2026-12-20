"""Test display-only screens without archived data or an upstream checkout."""

import json

import log_source_overlap_replay as study
import pytest
from test_log_funnel import POD, page
from test_log_handoff_pages import record

from triage import log_preview, log_severity

_EVENT = {
    "message": "request complete",
    "http.req.method": "POST",
    "http.req.path": "/cart",
    "http.resp.status": 500,
    "http.resp.took_ms": 12,
    "http.req.id": "synthetic-private",
}


def _inputs(lines, multi=False):
    params, text = page(
        total=len(lines),
        available=len(lines),
        excluded=0,
        include=None,
        exclude=None,
        limit=None,
    )
    _, footer = log_preview.split_output(text)
    if multi:
        footer = footer.replace("Total logs found", "- Container(s): Multiple containers\nTotal logs found")
    raw = record(("success", (params, "\n".join(lines) + "\n" + footer)))
    (row,) = study.selection.peers.handoff._trace(raw["messages"], raw["tool_calls"])
    assert row["shown"] == len(lines) and row["multiple_containers"] is multi
    return row, raw["tool_calls"][0]


@pytest.mark.parametrize(
    "text, pairs, copies, extra, even, adjacent, any_adjacent",
    [
        ("", 0, 0, 0, 0, 0, 0),
        ("a", 0, 0, 0, 0, 0, 0),
        ("aa", 1, 2, 1, 1, 1, 1),
        ("aaa", 1, 3, 2, 0, 0, 1),
        ("aabb", 2, 4, 2, 1, 1, 1),
        ("abab", 2, 4, 2, 1, 0, 0),
        ("abba", 2, 4, 2, 1, 0, 1),
        ("aabbbac", 2, 6, 4, 0, 0, 1),
    ],
)
def test_pair_counts_are_per_exact_line(text, pairs, copies, extra, even, adjacent, any_adjacent):
    result = study._stats(list(enumerate(text)))
    assert result["eligible_pages"] == int(len(text) >= 2)
    assert result["pages"] == int(bool(text)) and result["rows"] == len(text)
    assert result["repeated_pages"] == int(bool(pairs))
    assert (result["disjoint_pairs"], result["repeated_rows"], result["excess_rows"]) == (
        pairs,
        copies,
        extra,
    )
    assert (result["all_even_pages"], result["all_adjacent_pages"]) == (even, adjacent)
    assert result["any_adjacent_pages"] == any_adjacent


def test_identical_bodies_on_different_containers_do_not_match():
    text = json.dumps(_EVENT)
    a, b = (f"{POD}/{name}: {text}" for name in ("server", "sidecar"))
    full, cart = study._page(*_inputs([a, b], multi=True))
    assert full["rows"] == 2 and not full["repeated_pages"]
    assert cart["rows"] == 1 and not cart["repeated_pages"]
    assert all(value not in json.dumps([full, cart]) for value in (POD, "private", "sidecar"))


def test_blank_content_keeps_its_container_label():
    a, b = (f"{POD}/{name}: " for name in ("server", "sidecar"))
    full, cart = study._page(*_inputs([a, b, a], multi=True))
    assert full["blank_content_rows"] == full["rows"] == 3
    assert full["disjoint_pairs"] == 1 and full["repeated_rows"] == 2
    assert not full["all_even_pages"] and not cart["rows"]


def test_cart_positions_keep_original_neighbors_and_all_statuses():
    a, b = [json.dumps({**_EVENT, "http.resp.status": status}) for status in (500, 302)]
    full, cart = study._page(*_inputs([a, b, "unrelated", b, a]))
    assert full["rows"] == 5 and not full["all_even_pages"]
    assert cart["rows"] == 4 and cart["all_even_pages"]
    assert cart["disjoint_pairs"] == 2 and not cart["any_adjacent_pages"]
    assert not cart["all_adjacent_pages"]


def test_display_equality_is_not_json_normalization_or_request_matching():
    text = json.dumps(_EVENT)
    raw, cart = study._page(*_inputs([text, " " + text, json.dumps(_EVENT, separators=(",", ":"))]))
    assert raw["rows"] == cart["rows"] == 3
    assert not cart["disjoint_pairs"] and not raw["disjoint_pairs"]


@pytest.mark.parametrize(
    "text",
    [
        '{"message": "broken"',
        '{"message":"noise",' + json.dumps(_EVENT)[1:],
        json.dumps({"nested": _EVENT}),
        json.dumps({**_EVENT, "namespace": "other"}),
        json.dumps({**_EVENT, "http.req.method": "GET"}),
        json.dumps({**_EVENT, "http.resp.status": True}),
        json.dumps({**_EVENT, "pod_name": "other"}),
        json.dumps({**_EVENT, "padding": "x" * log_severity._MAX_LINE}),
    ],
)
def test_invalid_or_non_target_lines_remain_in_the_page_denominator(text):
    raw, cart = study._page(*_inputs([text, text]))
    assert raw["disjoint_pairs"] == 1 and not cart["rows"]


def test_verify_envelope_before_looking_at_line_identity():
    row, call = _inputs(["one", "two"])
    row["shown"] += 1
    with pytest.raises(ValueError):
        study._page(row, call)
