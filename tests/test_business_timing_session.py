"""Pipe-level privacy, replay integrity and accounting for the Charge draft protocol."""

import json
from io import BytesIO

import pytest
from test_business_timing_pairs_capture import manifest

from experiments.business import timing_pairs_capture as capture
from experiments.business import timing_session as s


@pytest.fixture
def suite(tmp_path):
    rows = manifest()
    run = tmp_path / "run"
    capture.export(rows, run)
    return run, tmp_path / "attempts", {v["target"]: k for k, v in rows.items()}


DRAFT = {"op": "draft", "locations": ["handler"]}
CLIENT = {"op": "read", "page": "client"}
SERVER = {"op": "read", "page": "server"}
RESIDUAL = {"op": "read", "page": "residual"}
FINAL = {"op": "submit", "locations": ["rpc_residual", "handler"]}
ACTIONS = [DRAFT, CLIENT, SERVER, RESIDUAL, FINAL]


def play(suite, name, actions=ACTIONS, *, advice=True, limit=3):
    run, logs, ids = suite
    output = BytesIO()
    data = b"".join(a if type(a) is bytes else s._line(a) for a in actions)
    s.play(run, ids[name], logs, BytesIO(data), output, advice=advice, limit=limit)
    return [json.loads(line) for line in output.getvalue().splitlines()]


def test_hidden_residual_only_changes_queried_band(suite):
    run, logs, ids = suite
    a = play(suite, "handler")
    b = play(suite, "handler+rpc_residual")
    assert a[:4] == b[:4] and a[-1] == b[-1] == {"received": True}
    assert a[4]["bands"] == {"rpc_uncovered": "short"}
    assert b[4]["bands"] == {"rpc_uncovered": "long"}
    assert set(a[0]) == {"budget", "prompt", "version", "initial", "requests", "choices"}
    assert a[1]["hint"] == {
        "status": "premature",
        "remaining": 6,
        "submitted_at": 1,
        "excluded_at": None,
        "next_page": "client",
    }
    for ticket in ids.values():
        assert ticket not in json.dumps(a)
    result = s.score(run, logs, advice=True)
    assert result["tasks"] == 22
    assert result["totals"] == {
        "valid": 2,
        "invalid": 0,
        "missing": 20,
        "before_exact": 1,
        "after_exact": 1,
        "before_supported_exact": 0,
        "after_supported_exact": 1,
        "gained": 1,
        "lost": 1,
        "queries": 6,
        "after_draft_queries": 6,
    }
    assert result["results"][ids["handler"]]["after"]["check"]["excluded_at"] == 3
    with pytest.raises(FileExistsError):
        play(suite, "handler")


def test_blind_answer_and_draft_are_separate(suite):
    run, logs, _ids = suite
    a = play(suite, "handler", [CLIENT, DRAFT, {"op": "submit", "locations": ["handler"]}], advice=False)
    assert a[2:] == [{"received": True}] * 2
    summary = s.score(run, logs)["totals"]
    assert summary["before_exact"] == summary["after_exact"] == 1
    assert summary["queries"] == 1 and summary["after_draft_queries"] == 0
    assert summary["after_supported_exact"] == 0
    assert s.score(run, logs, advice=True)["totals"]["invalid"] == 1
    assert s.score(run, logs, limit=2)["totals"]["invalid"] == 1


def test_null_and_normal_distinct_and_draft_respects_exhausted_budget(suite):
    run, logs, ids = suite
    actions = [{"op": "draft", "locations": None}, {"op": "submit", "locations": []}]
    a = play(suite, "normal", actions, limit=0)
    b = play(suite, "handler", actions, limit=0)
    assert a[1]["hint"]["next_page"] is None and b[1]["hint"]["next_page"] is None
    result = s.score(run, logs, advice=True, limit=0)
    assert result["totals"]["gained"] == 1
    assert result["results"][ids["normal"]]["before"]["outcome"] == "abstained"
    assert result["results"][ids["handler"]]["after"]["outcome"] == "wrong"


@pytest.mark.parametrize(
    "actions",
    [
        [],
        [CLIENT],
        [FINAL],
        [DRAFT, DRAFT],
        [DRAFT, CLIENT, CLIENT],
        [RESIDUAL],
        [DRAFT, {"op": "read", "page": "server", "target": "hidden"}],
        [DRAFT, {"op": "submit", "locations": ["handler", "handler"]}],
        [{"op": "draft", "locations": ["handler", "client_before", "rpc_residual"]}],
        [{"op": "draft", "locations": ["network"]}],
        [{"op": "draft", "locations": False}],
        [DRAFT, {"op": "read", "page": ["client"]}],
        [DRAFT, SERVER, RESIDUAL],
        [b'{"op":"draft","op":"draft","locations":null}\n'],
        [b"!" * 5000 + b"\n"],
        [b"[]\n"],
        [b"\xff\n"],
        [b'{"op":"draft","locations":null}'],
    ],
)
def test_invalid_attempts_stay_in_denominator(suite, actions):
    run, logs, _ = suite
    replies = play(suite, "normal", actions)
    assert replies[-1] == {"error": "invalid_request"}
    result = s.score(run, logs, advice=True)
    assert result["tasks"] == 22 and result["totals"]["invalid"] == 1 and result["totals"]["missing"] == 21


@pytest.mark.parametrize(
    "bad", ["header", "receipt", "advice", "cut", "after", "length", "unknown", "duplicate", "copy"]
)
def test_recompute_every_reply(suite, bad):
    run, logs, ids = suite
    play(suite, "handler")
    path = logs / (ids["handler"] + ".jsonl")
    lines = path.read_bytes().splitlines(keepends=True)
    if bad == "header":
        lines[0] = lines[0].replace(b'"limit":3', b'"limit":3.0')
    if bad == "receipt":
        lines[4] = lines[4].replace(b"short", b"long")
    if bad == "advice":
        lines[1] = lines[1].replace(b"premature", b"supported")
    if bad == "cut":
        lines = lines[:-1]
    if bad == "after":
        lines.append(lines[-1])
    if bad == "length":
        lines = [b"x" * 32769]
    if bad == "unknown":
        lines[1] = b'{"reply":null}\n'
    if bad == "duplicate":
        lines[1] = b'{"reply":null,"reply":true}\n'
    if bad == "copy":
        path.rename(logs / (ids["handler+rpc_residual"] + ".jsonl"))
    else:
        path.write_bytes(b"".join(lines))
    totals = s.score(run, logs, advice=True)["totals"]
    assert totals["invalid"] == 1 and totals["valid"] == 0


def test_boundaries(suite):
    run, logs, ids = suite
    name = ids["handler"]
    for ticket, folder, count in [
        ("../x", logs, 3),
        (name, run / "local", 1),
        (name, logs, True),
        (name, logs, 4),
    ]:
        with pytest.raises(ValueError):
            s.play(run, ticket, folder, BytesIO(), BytesIO(), limit=count)
    assert not logs.exists()
    assert play(suite, "handler", limit=1)[-1] == {"error": "invalid_request"}
    (logs / "extra").touch()
    with pytest.raises(ValueError, match="unexpected"):
        s.score(run, logs)


def test_reject_raw_fields_even_on_unread_pages(suite):
    run, logs, ids = suite
    path = run / "tasks" / (ids["handler"] + ".json")
    data = json.loads(path.read_bytes())
    data["residual"]["time_us"] = 200000
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        play(suite, "handler", [DRAFT, FINAL])
    assert not logs.exists()
