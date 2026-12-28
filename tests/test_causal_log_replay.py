"""Check the public replay ledger and synthetic streams without loading Holmes."""

import csv
import io
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import causal_log_replay as replay

DOCS = Path(__file__).resolve().parents[1] / "docs"
LEDGER = DOCS / "CAUSAL_LOG_REPLAY.csv"


def test_public_visibility_and_direction_for_each_merge():
    result = replay.summary(DOCS)
    assert result["tied"] == result["order_sensitive"] == 299
    assert result["lost"] == [63, 223]
    for order, aligned, tail_aligned in [("client", 29, 1), ("server", 40, 0)]:
        # D retains the receipt of #296 but neither complete process pair.
        expected = {
            "A": (1196, 298, 298, 298, aligned),
            "B": (1200, 300, 300, 298, aligned),
            "C": (1200, 300, 300, 300, None),
            "D": (6000, 5, 4, 4, tail_aligned),
            "E": (184640, 298, 298, 298, aligned),
        }
        for arm, (lines, received, complete, ordered, protocol) in expected.items():
            stats = result["ordering"][order][arm]
            assert stats["lines"] == lines
            assert stats["received"] == received
            assert stats["complete"] == complete
            assert stats["client_pair"] == stats["server_pair"] == ordered
            assert stats["protocol_order"] == protocol


def test_equal_millisecond_direction_and_two_restored_replies():
    rows = replay.verify(LEDGER, DOCS)
    assert len(rows) == 600
    sensitive = {
        i
        for i in range(1, 301)
        if rows[i, "client"]["B_view"] != rows[i, "server"]["B_view"]
    }
    assert sensitive == {
        i for i in range(1, 301) if rows[i, "client"]["same_ms"] == "1"
    }
    for role, before, restored, native, clipped in [
        ("client", "01", ["2301", "3201"], "0312", "32"),
        ("server", "10", ["2310", "2310"], "1203", "23"),
    ]:
        for i, after in zip((63, 223), restored, strict=True):
            row = rows[i, role]
            assert row["A_view"] == row["E_view"] == before
            assert row["B_view"] == after
            assert row["C_view"] == native and row["D_view"] == "-"
        assert rows[296, role]["D_view"] == clipped
        assert rows[1, role]["E_lines"] == "1202"


def _in_memory(rows):
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return SimpleNamespace(open=lambda **_: io.StringIO(buf.getvalue()))


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("request", "0"),
        ("order", "bad"),
        ("same_ms", "0"),
        *((f"{arm}_lines", "0") for arm in "ABCDE"),
        *((f"{arm}_view", "0123") for arm in "ABCDE"),
    ],
)
def test_reject_tampered_ledger(key, bad):
    rows = list(csv.reader(LEDGER.read_text("utf8").splitlines()))
    rows[1][rows[0].index(key)] = bad
    with pytest.raises(ValueError):
        replay.verify(_in_memory(rows), DOCS)


def test_reject_missing_and_duplicate_even_if_total_is_intact():
    rows = list(csv.reader(LEDGER.read_text("utf8").splitlines()))
    with pytest.raises(ValueError, match="missing"):
        replay.verify(_in_memory(rows[:-1]), DOCS)
    with pytest.raises(ValueError, match="identity"):
        replay.verify(_in_memory([*rows[:-1], rows[1]]), DOCS)


def _streams():
    streams = {"client": [], "server": []}
    rows = []
    for i in range(1200):
        seq, phase = divmod(i, 4)
        role = "client" if phase in (0, 3) else "server"
        wall = 2_000_000_000 + i
        mono = 100 + len(streams[role])
        stamp = f"1970-01-01T00:00:02.{i:09d}Z"
        streams[role].append(f"{stamp} {json.dumps([seq + 1, phase, wall, mono])}")
        rows.append([wall - 1_000_000_000, mono - 100, 1_000_000_000 + i])
    return {
        role: "\n".join([*lines, "1970-01-01T00:00:03Z done"])
        for role, lines in streams.items()
    }, {"rows": rows}


@pytest.mark.parametrize("column", range(3))
def test_bind_every_clock_to_capture(column):
    raw, data = _streams()
    assert len(replay.binding(raw, data)) == 1200
    data["rows"][1198][column] += 1
    with pytest.raises(ValueError, match="same capture"):
        replay.binding(raw, data)


def test_incomplete_or_reordered_stream_cannot_bind():
    raw, data = _streams()
    with pytest.raises(ValueError, match="size"):
        replay.binding(raw, {"rows": data["rows"][:-1]})
    lines = raw["client"].splitlines()
    lines[0], lines[1] = lines[1], lines[0]
    with pytest.raises(ValueError, match="sequence"):
        replay.binding(raw | {"client": "\n".join(lines)}, data)


def _event(request, phase, ms):
    return SimpleNamespace(
        content=json.dumps([request, phase, 1, 2]),
        timestamp_ms=ms,
        container="client" if phase in (0, 3) else "server",
    )


def _select(lines, params):
    ordered = sorted(lines, key=lambda x: x.timestamp_ms)
    if hasattr(params, "filter"):
        ordered = [x for x in ordered if re.search(params.filter, x.content)]
    if hasattr(params, "start_time"):
        ordered = [
            x for x in ordered if params.start_time <= x.timestamp_ms <= params.end_time
        ]
    return (ordered[-getattr(params, "limit", len(lines)) :],)


def test_exact_id_and_isolating_the_time_and_limit_filters():
    api = SimpleNamespace(FetchPodLogsParams=SimpleNamespace, filter_logs=_select)
    records = [
        _event(1, 0, 2100),
        _event(1, 3, 1800),
        _event(1, 1, 2100),
        _event(1, 2, 1900),
    ]
    records.extend(
        _event(key, phase, 3000)
        for key in (10, 11, 12, 100, 101, 110)
        for phase in range(4)
    )
    assert replay.read(api, SimpleNamespace(logs=records), 2000, 4000, 1) == (
        1,
        2,
        "01",
        4,
        "3201",
        4,
        "0312",
        20,
        "-",
        26,
        "01",
    )


def test_wrong_container_and_duplicate_phase_rejected():
    matcher = re.compile(r"^\[1, ")
    event = _event(1, 0, 100)
    with pytest.raises(ValueError, match="association"):
        replay.project([event, event], matcher)
    event.container = "server"
    with pytest.raises(ValueError, match="association"):
        replay.project([event], matcher)
