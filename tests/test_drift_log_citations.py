"""Only numeric correspondence, without interpreting the table or judging an author."""

from __future__ import annotations

from copy import deepcopy

import pytest
from test_drift_log_limit_checks import _joint
from test_drift_route_checks import _messages
from test_drift_verified_prompt import _boundaries
from test_route_counts import END, POD, START, success

from scripts import drift_log_citation_replay as replay
from triage import decision_log_citations as audit

_HEADER = "| Pod | 📊 private-field | 样本 |\r\n|---|---:|:---:|\r\n"
_LINE = f"| {POD} | 101（#1） | 79 (#2) |"
_DRAFT = _HEADER + _LINE


def _check(draft=_DRAFT, history=None):
    return audit.review(_joint()[:-1] if history is None else history, draft)


def _pair(a, b):
    rows = _messages(a, b)
    return [
        {"role": "assistant", "tool_calls": [rows[0]["tool_calls"][0], rows[2]["tool_calls"][0]]},
        rows[3],
        rows[1],
    ]


def test_raw_offsets_with_astral_header_crlf_and_two_types_of_parentheses():
    result = _check(_DRAFT + "\r\n\r\n附注")
    assert result["state"] == "checked" and not result["unverified_rows"]
    a, b = result["cells"]
    for i, (cell, stage, number) in enumerate([(a, "matched", "101"), (b, "available", "79")], 1):
        assert (cell["line"], cell["column"], cell["issued"], cell["stage"]) == (3, i + 1, i, stage)
        assert _DRAFT[slice(*cell["number_span"])] == number
        assert _DRAFT[slice(*cell["citation_span"])] == f"#{i}"
    assert [(c["matched"], c["available"]) for c in (a, b)] == [(101, 85), (91, 79)]
    assert not any(part in str(result) for part in ("private", POD, "http.req", START, END, "📊"))
    changed = _check(_DRAFT.replace("101", "85"))
    assert changed["cells"][0]["stage"] == "available"
    assert changed["cells"][1]["stage"] == "available"


def test_unverified_values_and_unknown_citations_are_not_echoed():
    r = _check(_DRAFT.replace("101", "7865432"))
    assert r["cells"][0]["stage"] == "neither" and "7865432" not in str(r)
    r = _check(_DRAFT.replace("#1", "#7865432"))
    assert not r["cells"] and r["unverified_rows"] == [3] and "7865432" not in str(r)


@pytest.mark.parametrize(
    "replace",
    [
        ("#1", "#2"),
        ("101", "10,1"),
        ("101", "0101"),
        ("101", "１２３"),
        ("101", "-101"),
        ("101", "101/85"),
        ("101", "101\u200b"),
        ("#1", "#01"),
        ("#1", "#0"),
        ("#1", "#-1"),
        ("#1", "#１"),
        ("（", "("),
        ("（", " ["),
        ("79", "`79`"),
        ("#2", "#2/3"),
        ("Pod", "其他"),
        ("---:", "--:"),
        ("📊", "\u202e"),
        ("📊", "<br>"),
        ("\r\n", "\r"),
        ("\r\n", "\u2028"),
    ],
)
def test_ambiguous_or_unsupported_syntax_is_not_scored(replace):
    assert _check(_DRAFT.replace(*replace))["state"] == "not_checked"


@pytest.mark.parametrize("prefix", ["> ", "```\n", "撤回\n", "\n", "\ufeff", "    ", "x" * 65537])
def test_no_search_for_lookalike_tables(prefix):
    assert _check(prefix + _DRAFT)["state"] == "not_checked"


def test_checking_a_citation_does_not_verify_column_semantics():
    swapped = _HEADER + f"| {POD} | 79 (#2) | 101（#1） |"
    assert [p["stage"] for p in _check(swapped)["cells"]] == ["available", "matched"]
    swapped_numbers = _HEADER + f"| {POD} | 79 (#1) | 101（#2） |"
    assert [p["stage"] for p in _check(swapped_numbers)["cells"]] == ["neither", "neither"]
    pages = _pair(success(matched=101, available=79), success(three=True, matched=101, available=79))
    assert [p["stage"] for p in _check(swapped_numbers, pages)["cells"]] == ["available", "matched"]


def test_row_scope_and_complete_latest_batch_are_mandatory():
    h = _joint()[:-1]
    wrong_window = _joint()[:-1]
    # Keep the requested window and visible echo, footer and body consistent.
    before = "2025-12-31T23:57:00Z"
    fn = wrong_window[1]["tool_calls"][1]["function"]
    fn["arguments"] = fn["arguments"].replace(START, before)
    wrong_window[2]["content"] = wrong_window[2]["content"].replace(START, before)
    assert len(audit._sources(wrong_window, 1)) == 2
    corrupted = deepcopy(h)
    corrupted[2]["content"] = corrupted[2]["content"][:-80]
    equal = _pair(success(), success(three=True, matched=20, available=20))
    untrimmed = _pair(success(), success(three=True, available=1))
    previous = _messages(success(), success(three=True))[:-1]
    for r in [
        _check(_DRAFT.replace(POD, "frontend-other")),
        *(_check(history=x) for x in (wrong_window, corrupted, equal, untrimmed, previous)),
    ]:
        assert r["state"] == "checked" and not r["cells"] and r["unverified_rows"] == [3]


def test_wrong_row_does_not_clear_or_shift_earlier_offsets():
    draft = _DRAFT + "\r\n" + _LINE.replace("#1", "#3").replace("#2", "#4")
    result = _check(draft)
    assert result["cells"] == _check()["cells"] and result["unverified_rows"] == [4]
    assert _check(_DRAFT + "\n" + _LINE)["state"] == "not_checked"


def test_observer_has_no_write_or_compacted_fallback():
    actor, rows, _ = next(_boundaries(_joint()))
    first, saved = actor.first_verified, deepcopy(rows)
    read = actor.log_citation_checks
    check = read(rows, compacted=False, draft=_DRAFT)
    assert check == _check()
    check["cells"].clear()
    assert read(rows, compacted=False, draft=_DRAFT) == _check()
    assert first == actor.first_verified and saved == rows
    assert read(rows, compacted=True, draft=_DRAFT) is None
    assert read(rows[:-1], compacted=False, draft=_DRAFT) is None
    changed = deepcopy(rows)
    changed[0]["content"] = "other"
    assert read(changed, compacted=False, draft=_DRAFT) is None


def test_local_replay_refuses_unrecognized_material(tmp_path):
    (tmp_path / "firstU945.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        replay._local(tmp_path)
