"""Keep decision-time originals, the unmodified filter and the independent delay control apart."""

import json
from types import SimpleNamespace

import log_optional_controls as study
import pytest
from test_log_arguments import FIXED, broken
from test_log_filter_dispatch import _batch, _request

from triage import dispatch_draft

_PARAMS = {
    **FIXED,
    "start_time": "-120",
    "end_time": None,
    "filter": "include_secret",
    "exclude_filter": "exclude_secret",
}


def _trial(monkeypatch, *, mismatch=None):
    raw = broken(_PARAMS)
    calls = []

    def before(api, sent, stage, previous):
        assert sent == raw and stage == "before" and not previous
        previous.append({"result": {"params": {}}})
        return {
            "status": "missing_namespace",
            "params": 0,
            "warnings": 1,
            "backend_calls": int(mismatch == "backend"),
        }

    def invoke(arguments, lines, previous=(), *, expected=None):
        assert arguments == json.dumps(_PARAMS)
        calls.append((len(previous), tuple(expected)))
        if "exclude_secret" in lines:
            assert len(lines.splitlines()) == 4 and not expected
        elif not expected:
            assert len(lines.splitlines()) == 1
        else:
            assert (
                len(lines.splitlines()) == 4
                and tuple(expected) == study.paired._VISIBLE
            )
        return "success" if expected else "no_data", {
            "result": {
                "data": lines + ("drift" if previous and mismatch == "body" else "")
            }
        }

    def delayed(arguments, lines, previous, *, expected):
        q = json.loads(arguments)
        assert previous and len(lines.splitlines()) == 4
        assert {**q, "end_time": None} == _PARAMS
        assert expected == (
            study.paired._VISIBLE if q["end_time"] else study.paired._VISIBLE[1:]
        )

    monkeypatch.setattr(study.paired.upstream, "_step", before)
    results = study._quotes(
        SimpleNamespace(), invoke, delayed, raw, json.dumps(_PARAMS)
    )
    assert [n for n, _ in calls] == [0, 1] * 3
    return results


def test_distinguish_time_filter_and_exclusion_and_never_publish_the_inputs(
    monkeypatch,
):
    row = _trial(monkeypatch)
    assert "secret" not in json.dumps(row)
    assert study._summary([row]) == {
        "previews": 1,
        "inside_success": 1,
        "outside_no_data": 1,
        "excluded_no_data": 1,
        "lost_edge": 1,
        "preserved_edge": 1,
    }


@pytest.mark.parametrize("mismatch", ["backend", "body"])
def test_abort_if_original_read_logs_or_retry_changed_the_returned_page(
    monkeypatch, mismatch
):
    with pytest.raises(ValueError, match="inconsistent log controls"):
        _trial(monkeypatch, mismatch=mismatch)


def test_do_not_replay_an_extra_change():
    with pytest.raises(ValueError):
        study._quotes(
            None, None, None, broken(_PARAMS), json.dumps({**_PARAMS, "limit": 15})
        )


def test_select_only_the_requested_item_before_seeing_replies():
    prefix = [_batch(_request(1, broken(_PARAMS)))]
    ((row, before, after),) = study.options._freeze(prefix)
    assert row["state"] == "ready" and row["field"] == "filter"
    assert "secret" not in json.dumps(row)
    assert before == broken(_PARAMS) and after == json.dumps(_PARAMS)
    assert dispatch_draft.prepare(prefix, static_checks=True).message is None
