"""Synthetic row-level clocks, without executing any real calls."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import FIXED
from test_tool_followup_log import _page
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import checkout_markers as cli
from triage import checkout_markers as markers

_POD = "checkoutservice-private-test"
_MARKS = {
    "s": '[PlaceOrder] user_id="private-id"',
    "p": "payment went through (transaction_id: private-id)",
    "c": 'order confirmation email sent to "private-mail"',
    "x": "private-extra",
}


def _row(message, i):
    return {"message": _MARKS[message], "timestamp": f"2025-01-01T00:00:01.{i:09}Z", "severity": "info"}


def _make(pattern, stamps=None):
    return [_row(c, stamps[i] if stamps else i * 2_000_000) for i, c in enumerate(pattern)]


def _query(rows, **changes):
    params = {**FIXED, "filter": None, "pod_name": _POD, "limit": 100, **changes}
    header = _page(params).partition("\n")[2]
    suffix = header.replace("filtering: 1", "filtering: " + str(len(rows))).replace(
        "all 1 logs", f"all {len(rows)} logs"
    )
    text = "\n".join([*(json.dumps(item) for item in rows), suffix])
    return result(body=text, params=params)


def _audit(raw):
    original = deepcopy(raw)
    view = markers.inspect(raw)
    assert not view["rpc_linked"] and raw == original
    public = json.dumps(view)
    for term in ("private-", "tool_call_id", "2025-", "transaction_id", "timestamp", _POD):
        assert term not in public
    return view["pages"]


def test_interleaving_is_visible_and_does_not_link_an_order_by_proximity():
    [page] = _audit(_raw([_query(_make("spcsspcpc"))]))
    assert page["gaps"] == [
        {"paid_line": 2, "gap_ns": 2000000, "shape": "triplet"},
        {"paid_line": 6, "gap_ns": 2000000, "shape": "interleaved"},
        {"paid_line": 8, "gap_ns": 2000000, "shape": "interleaved"},
    ]
    assert page["shown"] == page["available"] == 9 and not page["omitted"]
    assert page["starts"] == page["paid"] == page["sent"] == 3


@pytest.mark.parametrize(
    "pattern,indices",
    [
        ("spxc", []),
        ("cps", []),
        ("sp", []),
        ("sppcc", [3]),
        ("ssppcc", [4]),
        ("pcspc", [1, 4]),
        ("xspc", [3]),
        ("spcs", [2]),
        ("spcc", [2]),
        ("spxpc", [4]),
    ],
)
def test_no_bridging_hidden_competition_and_unbalanced_pages_stay_unclassified(pattern, indices):
    pages = _audit(_raw([_query(_make(pattern))]))
    assert [p["paid_line"] for page in pages for p in page["gaps"]] == indices
    if pattern != "ssppcc":
        assert all(g["shape"] == "partial" for p in pages for g in p["gaps"])


def test_terminal_startup_rows_are_accounted_for_in_visible_line_numbers():
    rows = _make("xxxxspc")
    for row, prefix in zip(rows[:4], markers.payment_review._BOOT, strict=True):
        row["message"] = prefix + "private-config"
    [page] = _audit(_raw([_query(rows)]))
    assert page["gaps"] == [{"paid_line": 6, "gap_ns": 2_000_000, "shape": "triplet"}]
    rows[2]["message"] = "private-other"
    [page] = _audit(_raw([_query(rows)]))
    assert page["gaps"][0]["shape"] == "partial"


def test_no_cross_page_join_even_for_the_same_pod_and_keep_repeated_observations_separate():
    pair = _query(_make("spc"))
    raw = _raw([_query(_make("sp"))], [_query(_make("c"))], [pair], [pair])
    raw["tool_calls"].reverse()
    pages = _audit(raw)
    assert [(p["call"], p["visible_from"]) for p in pages] == [(2, 4), (1, 5)]
    assert pages[0]["gaps"] == pages[1]["gaps"]


@pytest.mark.parametrize(
    "change",
    [
        {"time": 0},
        {"container": "sidecar"},
        {"container_name": "foreign"},
        {"namespace": "other"},
        {"hostname": "private-wrong"},
        {"pod": "private-wrong"},
        {"pod_name": "private-wrong"},
        {"level": "error"},
        {"severity": "warn"},
        {"message": None},
        {"timestamp": "2025-01-01T00:02:00Z"},
        {"timestamp": "2025-01-01T00:00:00Z"},
        {"timestamp": "2025-01-01T00:00:01.010Z"},
        {"timestamp": "2025-01-01T00:00:01.002"},
        {"timestamp": "2025-01-01T00:00:01.0020000009Z"},
    ],
)
def test_timestamps_and_pod_sources_must_agree_for_every_row(change):
    rows = _make("spcspc")
    rows[1].update(change)
    assert not _audit(_raw([_query(rows)]))


@pytest.mark.parametrize("mode", ["body", "name", "code", "id", "footer"])
def test_corrupt_page_does_not_fabricate_an_interval(mode):
    raw = _raw([_query(_make("spc"))])
    call = raw["tool_calls"][0]
    if mode == "body":
        call["result"]["data"] += "extra"
    elif mode == "name":
        call["result"]["name"] = "private-fake"
    elif mode == "id":
        call["result"]["tool_call_id"] = "private-fake"
    elif mode == "code":
        call["return_code"] = True
    else:
        for entry, key in [(raw["messages"][3], "content"), (call["result"], "data")]:
            entry[key] = entry[key].replace("all 3 logs", "all 4 logs")
    assert not _audit(raw)


def test_cli_interval_is_inclusive_without_rounding_and_uses_only_named_source(tmp_path, monkeypatch, capsys):
    rows = _make(
        "spcspcspc", [0, 11, 1_000_011, 2_000_000, 3_000_000, 6_000_000, 6_000_001, 6_000_002, 9_000_003]
    )
    raw = _raw([_query(rows)])
    monkeypatch.setattr(cli.trajectory_cost, "DEFAULT", tmp_path)
    (tmp_path / "FL04-r2.json").write_text(json.dumps(raw), encoding="utf8")
    cli.main(["--run", "FL04-r2", "--between-ms", "1", "3", "--json"])
    data = json.loads(capsys.readouterr().out)
    [page] = data["runs"]["FL04-r2"]["pages"]
    assert page["within"] == 2
    assert page["min_ns"] == 1_000_000 and page["max_ns"] == 3_000_001
    assert page["median_ns"] == 3_000_000
    assert data["summary"]["shape_counts"] == {"triplet": 3}
    assert "1 至 3 毫秒内有 2 对" in cli.render(data)
    assert "private-" not in cli.render(data)
    with pytest.raises(ValueError):
        cli.collect("outside")
    for interval in [(3, 1), (-1, 0), (0, False), (0, 1.0), (0, 1, 2)]:
        with pytest.raises(ValueError):
            cli.collect("FL04-r2", interval)
