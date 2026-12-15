"""Synthetic label and display contracts, runnable without upstream dependencies."""

import json
from types import SimpleNamespace

import pytest

from scripts import log_status_repro as replay
from triage.log_status import STATUS_PATTERN
from triage.request_sample import completions


def test_truth_is_independent_of_the_text_filter():
    assert replay.FILTERS == {
        "bare": "error|warn|500",
        "field": "error|warn|" + STATUS_PATTERN,
    }
    for _, rows in replay.CASES.values():
        assert list(rows) == sorted(rows, key=lambda r: r.ms)
        for row in rows:
            parsed = list(completions(row.text))
            assert (row.kind == "http_500") == bool(
                parsed and parsed[0][1].status == 500
            )
            assert (row.kind in ("warn", "error")) == any(
                w in row.text.lower() for w in ("warn", "error")
            )
    for row, key in zip(
        replay._NOISE, ("timestamp", "http.req.id", "http.resp.took_ms")
    ):
        assert [k for k, v in json.loads(row.text).items() if "500" in str(v)] == [key]


# Hand-listed text hits within the second, before retaining the latest page.
_BOTH = (range(1, 8), range(1, 5))
_EXPECTED = {
    "uncapped": _BOTH,
    "numeric_tail": _BOTH,
    "too_small": _BOTH,
    "recent_status": (range(5), [3, 4]),
    "nested_tail": (range(3), range(3)),
    "escaped_key": ([0], []),
    "other_formats": ([0, 1, 2, 4], [2]),
    "healthy": ([1, 2, 3], []),
    "clean": ([], []),
}


def _run(name):
    limit, rows = replay.CASES[name]
    calls = []

    def fake_tool(tool, params):
        assert not tool._fetch_kubectl_logs(params, previous=True)
        lines = tool._fetch_kubectl_logs(params, previous=False)
        calls.append((lines, vars(params)))
        hits = _EXPECTED[name][len(calls) - 1]
        visible = [rows[i].text for i in hits[-limit:]]
        total = len(hits)
        matched = total + (2 if rows == replay._EARLY else 0)
        display = f"all {total} " + ("filtered " if total != len(rows) else "") + "logs"
        if total > limit:
            display = (
                f"latest {limit} of {total} filtered logs ({total - limit} omitted)"
            )
        rule = "=" * 80
        data = "\n".join(
            [
                *visible,
                rule,
                "LOG QUERY METADATA",
                rule,
                f"Total logs found before filtering: {len(rows)}",
                f"Matched: {matched} logs",
                f"Display: Showing {display}",
                rule,
            ]
        )
        return SimpleNamespace(status="success" if visible else "no_data", data=data)

    api = SimpleNamespace(
        FetchPodLogsParams=SimpleNamespace,
        fetch_pod_logs=fake_tool,
        _parse_kubectl_logs=lambda _, lines: lines,
    )
    view = replay.run_case(api, limit, rows)
    (first, bare), (second, field) = calls
    assert first == second
    assert bare["filter"] == replay.FILTERS["bare"]
    assert field == bare | {"filter": replay.FILTERS["field"]}
    assert field["limit"] == limit
    assert field["start_time"] == replay.pinned._at(0)
    assert field["end_time"] == replay.pinned._at(1000)
    return view


def test_real_hits_are_recovered_only_when_limit_and_time_order_allow_it():
    uncapped = _run("uncapped")
    assert uncapped["bare"]["text_matches_before_time"] == 9
    assert uncapped["bare"]["in_window_before_limit"] == 7
    assert uncapped["bare"]["tp"] == uncapped["field"]["tp"] == 4
    tail = _run("numeric_tail")
    assert tail["added"] == {"http_500": 2, "error": 1}
    assert tail["lost"] == {"timestamp": 1, "request_id": 1, "duration": 1}
    assert tail["bare"]["recall"] == 0.25 and tail["field"]["recall"] == 1
    short = _run("too_small")
    assert short["added"] == {"error": 1, "warn": 1} and short["field"]["fn"] == 2
    recent = _run("recent_status")
    assert recent["bare"]["tp"] == recent["field"]["tp"] == 2


def test_nested_and_escaped_keys_and_other_errors_are_not_equivalent_to_target():
    nested = _run("nested_tail")
    assert nested["field"]["shown_by_kind"] == {"other_message": 1, "nested": 1}
    assert nested["field"]["tp"] == 0 and nested["field"]["fn"] == 1
    assert _run("escaped_key")["lost"] == {"http_500": 1}
    other = _run("other_formats")
    assert other["lost"] == {"plain_text": 1, "upstream_text": 1, "other_5xx": 1}
    assert other["in_window"]["other_5xx"] == 3
    assert other["field"]["shown_by_kind"] == {"warn": 1}


def test_no_targets_do_not_manufacture_recall():
    healthy = _run("healthy")
    assert healthy["bare"]["fp"] == 3 and healthy["field"]["fp"] == 0
    assert healthy["bare"]["recall"] is None and healthy["field"]["precision"] is None
    assert _run("clean")["bare"]["shown"] == 0


def test_incomplete_display_and_missing_source_abort(tmp_path, capsys):
    with pytest.raises(ValueError):
        replay._read(
            SimpleNamespace(status="no_data", data=""),
            replay._EARLY,
            replay.FILTERS["bare"],
            4,
        )
    with pytest.raises(SystemExit) as exc:
        replay.main(["--source", str(tmp_path)])
    assert exc.value.code == 2 and not capsys.readouterr().out
