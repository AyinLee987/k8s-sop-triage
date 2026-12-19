"""A complete and useful export may differ from the ex ante priority."""

import pytest
from test_log_rotation_repro import _api

from scripts import log_budget_decisions as replay


def test_priority_does_not_establish_slow_request_evidence():
    api = _api([])
    first = replay._page(api, 4, 100, False)
    updated = replay._page(api, 9, 85, False)
    assert first == {"issued": 4, "limit": 100, "shown": 79, "slow": 79, "required": 51, "proves": True}
    assert updated == {"issued": 9, "limit": 85, "shown": 85, "slow": 83, "required": 84, "proves": False}
    assert not replay._page(api, 9, 100, False)["proves"]
    before = replay._page(api, 5, 93, False)
    other = replay._page(api, 5, 93, True)
    assert before["required"] == other["required"] == 93
    assert not before["proves"] and other["proves"]


@pytest.mark.parametrize("number,limit", [(2, 85), (9, 84), (4, 101), (1, 100)])
def test_unusable_export_cannot_count_as_complete(number, limit):
    with pytest.raises(ValueError):
        replay._page(_api([]), number, limit, False)
