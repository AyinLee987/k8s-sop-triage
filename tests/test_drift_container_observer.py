"""Observe only the current, completed batch for first container index errors."""

from copy import deepcopy

import pytest
from test_drift_container_fields_adversarial import _ROW, _page
from test_drift_endpoint_followup import _drive
from test_drift_verified_prompt import _boundaries
from test_table_container_evidence import _query
from test_table_container_retry import _failed
from test_tool_localization_query import _raw

from experiments.tableprinter import deployment_inventory as fixture
from scripts import drift_stream_replay
from triage import decision_drift


def _read(observer, rows, *, compacted=False):
    before = deepcopy((observer.current, observer.first_verified, rows))
    result = observer.first_container_followup(rows, compacted=compacted)
    assert (observer.current, observer.first_verified, rows) == before
    return result


@pytest.mark.parametrize("reverse", [False, True])
def test_current_receipts_only_and_never_the_same_batch(reverse):
    drive = _drive(
        [_failed(), _page()],
        [_page(), _page(params={"namespace": "other"})],
        [_query()],
        [_page(rows=[dict(_ROW, other=None, pic=None)])],
        [_page(params={"namespace": "other"})],
        reverse=reverse,
    )
    obs, rows, _ = next(drive)
    assert _read(obs, rows) == {"through_turn": 1, "pages": []}
    obs, rows, note = next(drive)
    assert note is None
    [page] = _read(obs, rows)["pages"]
    assert page["prior_issued"] == 1 and page["issued"] == 3 and page["second_visible"] == 1
    assert page["turn"] == 2 and page["visible_from"] == 3
    assert _read(obs, rows[:-1]) is None and _read(obs, rows, compacted=True) is None
    changed = deepcopy(rows)
    changed[3]["content"] += "tampered"
    assert _read(obs, changed) is None
    obs.first_verified[0].clear()
    obs.current.clear()
    page.clear()
    assert _read(obs, rows)["pages"][0]["prior_issued"] == 1
    prev = rows
    obs, rows, _ = next(drive)
    assert _read(obs, prev) is None
    [page] = _read(obs, rows)["pages"]
    assert page["issued"] == 5 and page["no_second"] == 0
    obs, rows, _ = next(drive)
    [page] = _read(obs, rows)["pages"]
    assert page["issued"] == 6 and page["second_unknown"] == 1 and "no_second" not in page
    obs, rows, _ = next(drive)
    assert _read(obs, rows) == {"through_turn": 5, "pages": []}


@pytest.mark.parametrize("key", ["name_first", "image_first"])
@pytest.mark.parametrize("reverse", [True, False])
def test_tied_origins_and_two_live_pages_agree_with_cli_without_counting_one_page_twice(key, reverse):
    first = _failed(columns=fixture.COLUMNS[key])
    h = _raw([_failed(), first], [_page(), _query()], [_failed()], [_page()])["messages"]
    if reverse:
        for i in (3, 6):
            h[i : i + 2] = reversed(h[i : i + 2])
    record = decision_drift.locate(h, compacted=False)
    batches = [_read(obs, rows) for obs, rows, _ in _boundaries(h)]
    assert [len(b["pages"]) for b in batches] == [0, 4, 0, 2]
    assert {p["prior_issued"] for p in batches[-1]["pages"]} == {1, 2}
    assert drift_stream_replay.check_container_batches(batches, record, h) == {
        "container_batches": 4,
        "container_links": 6,
        "container_pages": 3,
    }
    batches[-1]["pages"][0]["prior_issued"] = 5
    with pytest.raises(ValueError):
        drift_stream_replay.check_container_batches(batches, record, h)


def test_an_earlier_unrelated_finding_prevents_promoting_a_later_container_issue():
    from test_decision_log_time import _time

    drive = _drive([_time()], [_failed()], [_page()])
    for obs, rows, _ in drive:
        assert _read(obs, rows)["pages"] == []
