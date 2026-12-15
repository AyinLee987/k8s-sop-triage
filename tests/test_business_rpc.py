"""A trace export is a parent graph, not a sequence of timestamps."""

import json
from pathlib import Path

import pytest

from experiments.business.rpc_capture import Capture, link


def chain():
    return [
        {
            "service": "frontend",
            "kind": "client",
            "method": "PlaceOrder",
            "trace_id": "1" * 64,
            "span_id": "2" * 64,
            "parent_span_id": "5" * 64,
            "status": "unset",
            "duration_ns": 9300,
        },
        {
            "service": "checkoutservice",
            "kind": "server",
            "method": "PlaceOrder",
            "trace_id": "1" * 64,
            "span_id": "3" * 64,
            "parent_span_id": "2" * 64,
            "status": "unset",
            "duration_ns": 8941,
        },
        {
            "service": "checkoutservice",
            "kind": "client",
            "method": "Charge",
            "trace_id": "1" * 64,
            "span_id": "4" * 64,
            "parent_span_id": "3" * 64,
            "status": "unset",
            "duration_ns": 3210,
        },
    ]


def test_out_of_order():
    assert link(chain()[::-1]) == {"place_client": 9300, "place_server": 8941, "charge_client": 3210}


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.pop(),
        lambda r: r.append(r[-1]),
        lambda r: r[0].update(trace_id="f" * 64),
        lambda r: r[0].update(parent_span_id=r[2]["span_id"]),
        lambda r: r[1].update(parent_span_id=""),
        lambda r: r[2].update(parent_span_id=r[0]["span_id"]),
        lambda r: r[2].update(span_id=r[0]["span_id"]),
        lambda r: r[1].update(trace_id="0" * 64),
        lambda r: r[2].update(parent_span_id="bad"),
        lambda r: r[0].update(duration_ns=True),
        lambda r: r[0].update(duration_ns=-1),
        lambda r: r[0].update(duration_ns=0.1),
        lambda r: r[0].update(duration_ns=3600_000_000_001),
        lambda r: r[0].update(method="Charge"),
        lambda r: r[2].update(status="error"),
        lambda r: r[1].update(service="frontend"),
        lambda r: r[2].update(description="never print this"),
        lambda r: r.append({"conflict": True}),
        lambda r: r[2].update(kind="server"),
        lambda r: r[0].update(service=[]),
    ],
)
def test_invalid_path(change):
    rows = chain()
    change(rows)
    with pytest.raises(ValueError) as err:
        link(rows)
    assert "never print this" not in str(err.value)


def payload(rows):
    return b"".join((json.dumps(row) + "\n").encode() for row in rows)


def test_partial_then_paired(tmp_path, monkeypatch):
    c = Capture(tmp_path)
    rows = chain()
    next_rows = [dict(r, trace_id="b" * 64) for r in rows]
    responses = iter([PermissionError(), b"", payload(rows[:2]), payload(rows), payload(rows + next_rows)])

    def read(self):
        chunk = next(responses, payload(rows + next_rows))
        if isinstance(chunk, Exception):
            raise chunk
        return chunk

    monkeypatch.setattr(Path, "read_bytes", read)
    first, second = {}, {}
    c.observe(first)
    c.observe(second)
    result = c.finish({"ticket": {"sample": first, "recovery": second}}, 2)
    assert result["spans"] == 6 and result["tickets"]["ticket"]["sample"]["charge_client"] == 3210
    assert "1" * 64 not in json.dumps(result)


def test_break_on_ambiguous_or_late_export(tmp_path):
    c = Capture(tmp_path)
    batch = payload(chain())
    c.path.write_bytes(batch)
    c.observe({})
    c.path.write_bytes(batch + batch)
    with pytest.raises(ValueError, match="reused"):
        c.observe({})
    with pytest.raises(ValueError, match="late"):
        c.finish({}, 1)
    c.path.write_bytes(b"")
    with pytest.raises(ValueError, match="replaced"):
        c.observe({})


def test_timeout_torn_conflicting_or_missing(tmp_path):
    c = Capture(tmp_path)
    c.path.write_bytes(payload(chain()[:1]))
    with pytest.raises(RuntimeError, match="incomplete"):
        c.observe({}, 0.0)
    c.path.write_bytes(payload(chain())[:-1])
    with pytest.raises(ValueError, match="incomplete"):
        c.observe({})
    c.path.write_bytes(b'{"conflict":true}\n')
    with pytest.raises(ValueError, match="conflicting"):
        c.observe({})
