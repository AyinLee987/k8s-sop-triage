"""No attribution from a label change without both original reader boundaries and an intact page."""

from copy import copy
from types import SimpleNamespace

import pytest
from test_log_stages import POD

from triage import log_source_capture, log_streams


def fixture(previous="log-shipper", current="server", *, failed=False):
    def group(label):
        return [
            SimpleNamespace(container=f"{POD}/{item}", content="PRIVATE", timestamp_ms=51)
            for item in label.split(",")
            if item
        ]

    past, now = group(previous), group(current)
    reads = [
        (False, ("read", len(now), len(set(current.split(","))) > 1, 0)),
        (True, ("failed" if failed else "read", len(past), len(set(previous.split(","))) > 1, int(failed))),
    ]
    snapshots = [
        log_streams.snapshot(SimpleNamespace(logs=rows), src, flag, POD)
        for (flag, src), rows in zip(reads, (now, past), strict=True)
    ]
    return snapshots, reads, past + now


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "current,previous,kind",
    [
        ("server", "log-shipper", "different"),
        ("log-shipper", "server", "different"),
        ("server,log-shipper", "", "partial"),
        ("log-shipper", "", "helper"),
    ],
)
def test_exact_summary_never_includes_private_fields(current, previous, kind, reverse):
    streams, reads, rows = fixture(previous, current, failed=not previous)
    if reverse:
        streams.reverse()
    assert log_streams.verify(streams, reads, rows, rows) == (kind, kind == "partial")
    info = {
        "check": "sources",
        "current": "read",
        "previous": "read" if previous else "failed",
        "streams": kind,
    }
    text, optional = log_source_capture.parts(info)
    assert not optional
    assert ("容器标签不同" in text) == bool(previous)
    assert ("前一容器读取失败" in text) == (not previous)
    assert all(v not in text for v in (POD, "PRIVATE", "server", "log-shipper", "51"))
    with pytest.raises(ValueError):
        log_source_capture.parts({**info, "overlap": {"pairs": 1, "shown_pairs": 0}})


@pytest.mark.parametrize(
    "damage",
    [
        "cloned",
        "swapped",
        "duplicate",
        "row_count",
        "foreign",
        "unrecognized",
        "no_clock",
        "multi",
        "missing",
        "code",
        "side",
        "hidden",
        "label",
        "text",
        "stamp",
        "order",
        "bad_clock",
    ],
)
def test_only_proven_labels_order_and_membership(damage):
    streams, reads, rows = fixture()
    shown = list(rows)
    if damage == "cloned":
        rows[0] = copy(rows[0])
    elif damage == "swapped":
        rows.reverse()
    elif damage == "duplicate":
        rows[0] = rows[1]
    elif damage == "row_count":
        reads[0] = (False, ("read", 0, False, 0))
    elif damage in ("foreign", "unrecognized", "no_clock", "multi", "code", "bad_clock"):
        if damage == "foreign":
            rows[0].container = "other/log-shipper"
        elif damage == "unrecognized":
            rows[0].container = POD + "/unknown"
        elif damage == "no_clock":
            rows[0].timestamp_ms = None
        elif damage == "bad_clock":
            rows[0].timestamp_ms = True
        elif damage == "multi":
            reads[1] = (True, ("read", 1, True, 0))
        else:
            reads[1] = (True, ("read", 1, False, 1))
        streams[1] = log_streams.snapshot(SimpleNamespace(logs=rows[:1]), reads[1][1], True, POD)
    elif damage == "missing":
        streams.pop()
    elif damage == "side":
        streams[0] = streams[1]
    elif damage == "hidden":
        shown = [copy(rows[0])]
    elif damage == "label":
        rows[0].container = rows[1].container
        assert log_streams.includes_helper(streams, rows, POD)
    elif damage == "text":
        rows[1].content = "changed"
    elif damage == "stamp":
        rows[1].timestamp_ms = 56
    elif damage == "order":
        shown.reverse()
    with pytest.raises(ValueError):
        log_streams.verify(streams, reads, rows, shown)


@pytest.mark.parametrize("state", ["different", "partial", "helper", "unexpected"])
def test_notices_must_agree_with_reader_outcomes(state):
    with pytest.raises(ValueError):
        log_source_capture.parts(
            {
                "check": "sources",
                "current": "read",
                "previous": "failed" if state == "different" else "read",
                "streams": state,
            }
        )


def test_same_label_and_multilabel_success_are_not_implicit_switches():
    for args in (("server", "server"), ("log-shipper", "log-shipper"), ("log-shipper", "server,log-shipper")):
        streams, reads, rows = fixture(*args)
        with pytest.raises(ValueError):
            log_streams.verify(streams, reads, rows, rows)


def test_server_records_are_saved_once_and_kept_usable_for_mixed_comparisons(monkeypatch):
    original = log_streams.snapshot
    called = []

    def counted(reply, source, previous, pod):
        called.append(previous)
        return original(reply, source, previous, pod)

    _, reads, rows = fixture()
    monkeypatch.setattr(log_streams, "snapshot", counted)
    ordinary = SimpleNamespace(logs=rows[1:])
    group, stream = log_streams.capture(ordinary, reads[0][1], False, POD)
    assert group and stream is None and not called
    other, stream = log_streams.capture(SimpleNamespace(logs=rows[:1]), reads[1][1], True, POD)
    assert other is None and stream and called == [True]
    groups = [group, other]
    assert log_streams.verify([stream], reads, rows, rows, server_groups=groups) == ("different", False)
    assert not log_streams.includes_helper([], ordinary.logs, POD)
    rows[1].container = POD + "/other"
    with pytest.raises(ValueError):
        log_streams.verify([stream], reads, rows, rows, server_groups=groups)


@pytest.mark.parametrize("reverse", [False, True])
def test_two_normal_sources_keep_overlap_without_storing_a_second_snapshot(reverse):
    _, reads, rows = fixture("server", "server")
    groups = []
    for previous, source in reads[:: (-1 if reverse else 1)]:
        group, stream = log_streams.capture(
            SimpleNamespace(logs=[rows[0 if previous else 1]]), source, previous, POD
        )
        assert group is not None and stream is None
        groups.append(group)
    assert log_streams.log_reader_overlap.measure(groups, rows, rows) == {"pairs": 1, "shown_pairs": 1}
