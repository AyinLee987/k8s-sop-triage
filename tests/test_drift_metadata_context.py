"""Observe public text presence only in the applicable window."""

import pytest
from test_drift_metadata_first_cli import _other
from test_drift_metadata_rows import _ROW, _origin, _page
from test_tool_localization_query import _raw

from scripts import drift_metadata_context as context


@pytest.mark.parametrize("before,now", [(True, False), (False, True), (False, False), (True, True)])
def test_only_visible_public_text_up_to_the_draft_without_assigning_a_goal(before, now):
    raw = _raw([_origin()], [_origin(namespace="different")], [_other(), _page([_ROW])], [_page([_ROW])])
    messages = [m for m in raw["messages"] if m["role"] == "assistant"]
    for enabled, m in zip([True, before, now, True], messages[:-1], strict=True):
        m["content"] = "private" if enabled else "  "
    rows = context.opportunities(raw["messages"], raw["tool_calls"])
    assert "private" not in str(rows)
    assert [(v["prior_issued"], v["issued"], v["not_projected"]) for v in rows] == [
        (1, 3, True),
        (1, 4, False),
    ]
    assert context.count(rows) == {
        "queries": 2,
        "concurrent": 2,
        "same_turn": 2 * now,
        "same_turn_single": 0,
        "prior_window": 2 * before,
        "any_text": 2 * (before or now),
    }


def test_terminal_message_and_same_batch_do_not_supply_a_later_opportunity():
    raw = _raw([_origin(), _page([_ROW])])
    assert not context.opportunities(raw["messages"], raw["tool_calls"])
