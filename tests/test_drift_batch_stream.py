"""Completed snapshots stay independent. No saved histories, model calls or tools."""

import io
import json
import subprocess
import sys
from copy import deepcopy
from queue import Empty, Queue
from threading import Thread

import drift_batch_replay as audit
import pytest
from test_decision_log_time import _time
from test_decision_stream import _BAD, Sink
from test_dispatch_review_cli import _CLI
from test_drift_first_verified import _example
from test_drift_verified_prompt import _boundaries
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import decision_stream, dispatch_review
from triage import drift_prompt

_CMD = [sys.executable, "-B", "-I", "-S", str(_CLI), "--jsonl", "--verified-batch"]


def _wire(h):
    return json.dumps({"messages": h, "compacted": False}, ensure_ascii=False).encode()


def _run(*wires, mode="with-first", limit=65536):
    sink = Sink()
    assert decision_stream.serve(io.BytesIO(b"\r\n".join(wires)), sink, limit=limit, verified_batch=mode) == 0
    data = sink.getvalue()
    assert sink.ends == [i + 1 for i, b in enumerate(data) if b == 10]
    assert all(
        value not in data
        for value in (b"tool_call_id", b"private", b"edge-", b"stderr", b"request-", b"SENSITIVE")
    )
    packets = [audit._unpack(line, i) for i, line in enumerate(data.splitlines(), 1)]
    assert len(packets) == len(wires)
    return packets


@pytest.mark.parametrize(
    "extra", [{"sequence": True}, {"sequence": 1.0}, {"sequence": 2}, {"text": "private"}]
)
def test_replay_rejects_altered_envelopes(extra):
    line = json.dumps({"sequence": 1, "review": {}, **extra}).encode()
    with pytest.raises(ValueError):
        audit._unpack(line, 1)


def test_blocked_worker_has_a_deadline(monkeypatch):
    monkeypatch.setattr(audit, "STREAM", [*audit.PYTHON, "-c", "import time; time.sleep(30)"])
    with pytest.raises(Empty), audit.worker("current", timeout=0.2) as read:
        read(b"{}\n", 1)


def test_cold_start_on_later_batch_matches_real_observer_and_does_not_cache_any_lines():
    history = _raw([query(ADDRESS)], [query(IP, err=BAD_IP), _time()], [query(ADDRESS)], [_time()])[
        "messages"
    ]
    samples = []
    for actor, h, _ in _boundaries(history):
        expected = actor.first_verified_after_replies(h, compacted=False)
        row = {"version": 1, "state": "ready", **drift_prompt.verified_batch(h, compacted=False)}
        assert _run(_wire(h), mode="current") == [row]
        samples.append((_wire(h), {**row, "first_verified": expected["first_verified"]}))
    samples = [samples[i] for i in (3, 0, 2, 1, 0, 3)]
    results = _run(*(s for s, _ in samples))
    assert results == [v for _, v in samples]
    assert [v["issued"] for v in results[0]["first_verified"]] == [2, 3]
    assert "该请求的回包" in results[0]["first_verified"][0]["note"]
    assert results[2]["actions"] == [] and results[0]["actions"][0]["issued"] == 5


@pytest.mark.parametrize("reverse", [False, True])
def test_first_tie_is_not_an_alias_of_current_results(reverse):
    h = _example()["messages"][:-1]
    if reverse:
        h[-2:] = reversed(h[-2:])
    before = deepcopy(h)
    result = drift_prompt.verified_batch(h, compacted=False, with_first=True)
    assert [v["issued"] for v in result["first_verified"]] == [1, 2]
    result["actions"][0].clear()
    assert result["first_verified"][0]["issued"] == 1 and h == before


def test_bad_boundaries_do_not_leak_or_shift_later_results():
    h = _example()["messages"][:-1]
    good = _wire(h)
    invalid = [
        json.dumps(h).encode(),
        b"{}",
        b"\xff",
        b"",
        _wire([None]),
        _wire(h[:-1]),
        _wire(h + [h[-1]]),
        good.replace(b"false}", b"0}"),
        good.replace(b"false}", b"true}"),
        good.replace(b"false}", b'false,"compacted":false}'),
        good.replace(b"false}", b'false,"extra":true}'),
        _wire(_example()["messages"]),
        _wire([*h[:-1], {**h[-1], "tool_call_id": "other"}]),
        _wire([*h[:-1], {**h[-1], "token_count": True}]),
        _wire([*h[:-1], {**h[-1], "content": [{}]}]),
        _wire([*h[:-1], {**h[-1], "signature": "private"}]),
        *(
            _wire([*h[:-1], {**h[-1], "content": m}])
            for m in (drift_prompt._MARK, drift_prompt._VERIFIED, drift_prompt._SCOPE)
        ),
    ]
    first, *rest, last = _run(good, *invalid, good)
    assert rest == [_BAD] * len(invalid)
    assert first == last and first["state"] == "ready"
    assert _run(b"x" * len(good) + good, good, limit=len(good) + 2) == [_BAD, last]


@pytest.mark.parametrize(
    "bad",
    [
        ["--static-checks"],
        ["--incident-scope"],
        ["--json"],
        ["--monitor-scope"],
        ["--paired-issues"],
        ["--address-states"],
        ["--answer-scope"],
    ],
)
def test_incompatible_options_are_rejected(bad):
    with pytest.raises(SystemExit) as e:
        dispatch_review.main(["--jsonl", "--verified-batch", *bad])
    assert e.value.code == 2


@pytest.mark.parametrize("mode", [True, 1, "wrong", "", [], {}])
def test_only_known_modes_cross_the_transport_boundary(mode):
    with pytest.raises(ValueError):
        _run(b"{}", mode=mode)


@pytest.mark.parametrize("flags", [[], ["with-first"]])
def test_real_pipe_flushes_without_waiting_for_next_prefix_or_eof(tmp_path, flags):
    wire = _wire(_example()["messages"][:-1])
    with subprocess.Popen(
        [*_CMD, *flags], cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as proc:
        try:
            out = Queue()

            def read():
                for line in iter(proc.stdout.readline, b""):
                    out.put(line)

            reader = Thread(target=read, daemon=True)
            reader.start()
            for i, line in enumerate((wire, b"null", wire), 1):
                proc.stdin.write(line + b"\n")
                proc.stdin.flush()
                packet = json.loads(out.get(timeout=20))
                assert packet["sequence"] == i
                note = packet["review"]
                if i == 2:
                    assert note == _BAD
                else:
                    assert ("first_verified" in note) == bool(flags) and len(note["actions"]) == 2
            proc.stdin.close()
            assert proc.wait(timeout=15) == 0
            reader.join(timeout=5)
            assert not reader.is_alive() and out.empty() and not proc.stderr.read()
        finally:
            if proc.poll() is None:
                proc.kill()
    assert not list(tmp_path.iterdir())
