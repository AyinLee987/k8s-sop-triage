"""Safety properties of supplemental call ordering, independent of study scoring."""

import json
from copy import deepcopy

import pytest

from scripts import incident_boundaries as extra
from scripts import incident_events as events
from scripts import incident_run as runner

PRIVATE = "private-value"
BAD = "Read unavailable"


def raw(sequence):
    return b"\n".join(json.dumps(event).encode() for event in sequence)


def trace(*, same=False):
    rows = []
    starts = []
    ends = []
    for n in range(3):
        # The legal command has a value that could otherwise collide with
        # the temporary symbol of an unrelated invalid request.
        args = (
            {"command": "1"}
            if n == 0
            else {
                "command": "logs " + PRIVATE,
                "key": {"x": [1 if same else n, True, None, PRIVATE]},
            }
        )
        ok = n == 0
        text = PRIVATE if ok else BAD
        r = runner.reader.receipt(rows, "inspect", deepcopy(args), n, ok, text)
        rows.append(r)
        item = {
            "type": "mcp_tool_call",
            "id": PRIVATE + str(n),
            "tool": "inspect",
            "server": "oncall",
            "arguments": args,
        }
        result = {"content": [{"type": "text", "text": text}], "isError": not ok}
        starts.append(
            {
                "type": "item.started",
                "item": {**deepcopy(item), "status": "in_progress"},
            }
        )
        ends.append(
            {
                "type": "item.completed",
                "item": {**item, "status": "completed", "result": result},
            }
        )
    wrapper = {
        "type": "tool_call",
        "id": "exec",
        "tool": "exec",
        "namespace": "functions",
        "arguments": {"code": PRIVATE},
    }
    return [
        {"type": "item.started", "item": wrapper},
        *starts,
        *reversed(ends),
        {"type": "item.completed", "item": {**wrapper, "status": "completed"}},
        {"type": "turn.completed"},
    ], rows


def test_reverse_completion_and_unrecognized_arguments_are_redacted(tmp_path):
    sequence, rows = trace()
    stream = raw(sequence)
    snap = deepcopy(rows)
    record = events.compact(stream)
    old = deepcopy(record)
    positions = extra.project(stream, rows)
    assert extra.counts(positions) == (1, 0)
    assert [(q["start"], q["end"]) for q in positions] == [(1, 6), (2, 5), (3, 4)]
    assert [q["extra"] for q in positions] == [False, True, True]
    assert [q["ok"] for q in positions] == [True, False, False]
    runner.save_extra_boundaries(tmp_path, stream, rows, record)
    saved = (tmp_path / "boundaries.json").read_text()
    assert json.loads(saved) == positions
    for v in (PRIVATE, "arguments", "key", BAD, "logs", rows[1]["sha256"]):
        assert v not in saved
    assert rows == snap and record == old == events.compact(stream)
    assert record["issues"] == ["invalid_event"] and events.verify(record, rows)


def test_original_summary_does_not_depend_on_supplemental_capture(tmp_path, capsys):
    sequence, rows = trace()
    data = raw(sequence)
    runner.save_extra_boundaries(tmp_path, data, rows, {"issues": []})
    assert not list(tmp_path.iterdir())
    file = tmp_path / "boundaries.json"
    file.write_text("existing")
    runner.save_extra_boundaries(tmp_path, data, rows, events.compact(data))
    assert file.read_text() == "existing"
    assert "unavailable" in capsys.readouterr().err


def test_nonunique_signatures_abstain(tmp_path):
    seq, rows = trace(same=True)
    data = raw(seq)
    assert extra.project(data, rows) is None
    runner.save_extra_boundaries(tmp_path, data, rows, events.compact(data))
    assert not list(tmp_path.iterdir())


def test_client_start_order_is_distinct_from_server_receipt_order():
    seq, rows = trace()
    seq[2], seq[3] = seq[3], seq[2]
    p = extra.project(raw(seq), rows)
    assert [(x["issued"], x["start"]) for x in p] == [(1, 1), (2, 3), (3, 2)]


@pytest.mark.parametrize(
    "modify",
    [
        lambda seq, rows: seq.pop(3),
        lambda seq, rows: seq.pop(4),
        lambda seq, rows: rows.pop(),
        lambda seq, rows: rows[0].update(issued=True),
        lambda seq, rows: rows[1].update(ok=0),
        lambda seq, rows: rows[1].update(sha256="a" * 64),
        lambda seq, rows: rows[1]["arguments"]["key"]["x"].__setitem__(0, True),
        lambda seq, rows: seq[2]["item"]["arguments"]["key"]["x"].__setitem__(0, 1.0),
        lambda seq, rows: seq[4]["item"]["arguments"].update(key="different"),
        lambda seq, rows: seq[3]["item"].update(server="different"),
        lambda seq, rows: seq[3]["item"].update(id=seq[2]["item"]["id"]),
        lambda seq, rows: seq[4]["item"]["result"].update(is_error=False),
        lambda seq, rows: seq[4]["item"]["result"].update(isError=False),
        lambda seq, rows: seq[4]["item"]["result"]["content"][0].update(text="no"),
        lambda seq, rows: seq[4]["item"].update(result=None),
    ],
)
def test_edited_or_lossy_evidence_does_not_identify_a_position(modify):
    seq, rows = trace()
    modify(seq, rows)
    assert extra.project(raw(seq), rows) is None


def test_even_mutual_agreement_cannot_authorize_an_extra_field():
    seq, rows = trace()
    seq[4]["item"]["result"]["isError"] = False
    rows[2]["ok"] = True
    assert extra.project(raw(seq), rows) is None


def test_duplicate_object_fields_rejected_before_aliasing():
    seq, rows = trace()
    data = raw(seq)
    bad = data.replace(b'"key":', b'"key":0,"key":', 1)
    assert data != bad and extra.project(bad, rows) is None
