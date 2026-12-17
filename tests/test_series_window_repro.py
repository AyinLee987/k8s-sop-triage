"""Local controls for the synthetic window study. Never import Holmes in tests."""

import json
from collections import Counter

import pytest
from test_series_followup import _page

from scripts import series_window_repro as run
from triage import series_followup


def _entry(ms, kind):
    return json.loads(run._payment_line(ms, kind).split(" ", 2)[2])


def _reply(*rows, omitted=0):
    args = run._params(run._PAY, run._START, run._END, len(rows))
    _, text = _page(*rows, omitted=omitted, **args)
    return args, "success", text


def test_marker_requires_the_server_and_uses_half_open_application_time():
    a = _entry(run._START, "C")
    b = _entry(run._END, "C")
    c = _entry(run._END - 1, "C")
    d = _entry(run._START - 1, "C")
    other = [_entry(run._START, k) for k in "NT"]
    suspect = [
        {**a, key: value}
        for key, value in [
            ("pid", 0),
            ("hostname", "other"),
            ("severity", "warn"),
            ("name", "other"),
            ("time", str(a["time"])),
            ("timestamp", "x"),
        ]
    ]
    note = run._measure(_reply(a, b, c, d, *other, *suspect, omitted=2))
    assert note == {"earlier": 1, "inside": 2, "endpoint": 1, "shown": 12, "omitted": 2}


def test_two_sources_differ_only_in_rows_omitted_from_the_same_window():
    positive = run._payment("CC" + "N" * 79).splitlines()
    empty = run._payment("N" * 81).splitlines()
    assert len(positive) == len(empty) == 83
    assert [i for i, (x, y) in enumerate(zip(positive, empty, strict=True)) if x != y] == [1, 2]
    rows = [json.loads(line.split(" ", 2)[2]) for line in positive[-80:]]
    obs = run._measure(_reply(*rows, omitted=2))
    assert obs == {"earlier": 0, "inside": 0, "endpoint": 1, "shown": 80, "omitted": 2}


@pytest.mark.parametrize("issue", ["status", "pod", "clock", "counter", "time"])
def test_refuse_inconsistent_measurements(issue):
    args, status, text = _reply(_entry(run._END + int(issue == "time"), "C"))
    if issue == "status":
        status = "no_data"
    elif issue == "pod":
        args["pod_name"] = "other"
    elif issue == "clock":
        args["end_time"] = run.pinned._at(run._END + 1000)
    elif issue == "counter":
        text = text.replace("Display: Showing all 1", "Display: Showing all 2")
    with pytest.raises(ValueError):
        run._measure((args, status, text))


def test_unchanged_inputs_produce_only_a_time_change_without_consuming_later_entries():
    old = run._params(run._PAY, 0, 60000, 80)
    _, text = _page(_entry(20000, "C"), **old)
    target = run._params(run._CHECKOUT, run._START, run._END, 40)
    _, footer = _page(
        *[
            {"timestamp": run.pinned._at(run._START + i), "message": m, "severity": "info"}
            for i, m in enumerate(('[PlaceOrder] user_id="x"', "payment went through (x)"))
        ],
        **target,
    )
    args = run._history((old, "success", text), (target, "success", footer))
    advice = series_followup.preview(args, run._pending())
    assert advice and advice.params == run._params(run._PAY, run._START, run._END, 80)
    assert advice.summary["seconds"] == 240 and advice.summary["payments"][0]["before_ns"] == 60_000_000_000


def test_grid_enumerates_all_orders_once_per_cap_and_does_not_export_pages(monkeypatch):
    hits = Counter()

    def fake_case(api, checkout, kinds, limit):
        hits[(kinds, limit)] += 1
        suffix = (kinds + "E")[-limit:]
        return (None, None, "private"), (None, None, "private" + suffix), (kinds.count("C"), suffix.count("C"))

    monkeypatch.setattr(run.pinned, "_load", lambda src: None)
    monkeypatch.setattr(run, "_checkout", lambda api: None)
    monkeypatch.setattr(run, "_case", fake_case)
    data = run.reproduce(None)
    assert len(hits) == 227 and set(hits.values()) == {1}
    assert [r["visible"] for r in data["small"]] == [0, 16, 24, 24, 28, 30, 31]
    assert [r["ambiguous_replies"] for r in data["small"]] == [1, 1, 1, 1, 1, 1, 0]
    assert data["eighty"]["hidden_all"] == data["eighty"]["visible"] == 1
    assert "private" not in repr(data)


def test_source_hash_check_precedes_loading_dependency(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        run.main(["--source", str(tmp_path)])
    assert exc.value.code == 2
    result = capsys.readouterr()
    assert not result.out and str(tmp_path) not in result.err
