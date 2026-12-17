"""Independent lines and immediate replies. No access to saved investigations."""

import io
import json
import subprocess
import sys
from queue import Queue
from threading import Thread

import pytest
from test_dispatch_budget import _quote
from test_dispatch_review_cli import _CLI

from scripts import decision_stream as transport
from triage import decision_review

_OK = [{"role": "assistant", "content": "private-reply"}]
_LINE = json.dumps(_OK).encode()
_BAD = {"version": 1, "state": "invalid"}


class Sink(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.ends = []

    def flush(self):
        self.ends.append(self.tell())


def _run(raw, limit=4096):
    sink = Sink()
    assert transport.serve(io.BytesIO(raw), sink, limit=limit) == 0
    data = sink.getvalue()
    assert b"private" not in data
    assert sink.ends == [i + 1 for i, b in enumerate(data) if b == 10]
    records = [json.loads(line) for line in data.splitlines()]
    assert [r["sequence"] for r in records] == list(range(1, len(records) + 1))
    return [r["review"] for r in records]


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b" ",
        b"null",
        b"[]",
        b"{}",
        b"[0]",
        b"private",
        b"\xff",
        b"[NaN]",
        b"[[[[",
        b'[{"role":"user","role":"assistant","content":"private"}]',
        b'[{"role":"user","content":1e9999},{"role":"assistant","content":"ok"}]',
        b'[{"role":"user","content":"\\ud800"},{"role":"assistant","content":"ok"}]',
    ],
)
def test_invalid_records_are_never_echoed_or_retained(bad):
    expected = decision_review.review(_OK)
    assert _run(_LINE + b"\n" + bad + b"\n" + _LINE) == [expected, _BAD, expected]


@pytest.mark.parametrize("terminator", [b"\n", b"\r\n", b""])
def test_limit_includes_the_terminator(terminator):
    wire = _LINE + terminator
    assert _run(wire, len(wire)) == [decision_review.review(_OK)]
    assert _run(wire, len(wire) - 1) == [_BAD]


@pytest.mark.parametrize("count", [1, 2, 3, 17, 1000])
def test_drain_entire_oversize_without_parsing_a_valid_looking_tail(count):
    wire = _LINE + b"\n"
    invalid = b" " * (len(wire) * count) + wire
    assert _run(invalid + wire, len(wire)) == [_BAD, decision_review.review(_OK)]
    assert _run(invalid[:-1], len(wire)) == [_BAD]


def test_no_lines_or_negative_limit():
    assert not _run(b"")
    with pytest.raises(ValueError):
        _run(_LINE, 0)


def test_child_flushes_an_answer_before_next_request_or_eof(tmp_path):
    cmd = [sys.executable, "-B", "-I", "-S", str(_CLI), "--jsonl"]
    with subprocess.Popen(
        cmd, cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as proc:
        try:
            replies = Queue()

            def receive():
                for line in iter(proc.stdout.readline, b""):
                    replies.put(line)

            reader = Thread(target=receive, daemon=True)
            reader.start()
            for seq, row in enumerate([_quote(), None, _OK, _quote()], 1):
                proc.stdin.write(json.dumps(row).encode() + b"\n")
                proc.stdin.flush()
                reply = replies.get(timeout=25)
                assert b"private" not in reply and b"tool_call_id" not in reply
                assert json.loads(reply) == {"sequence": seq, "review": decision_review.review(row)}
            proc.stdin.close()
            assert proc.wait(timeout=15) == 0
            reader.join(timeout=5)
            assert replies.empty() and not reader.is_alive() and not proc.stderr.read()
        finally:
            if proc.poll() is None:
                proc.kill()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "args", [["--turn", "1"], ["--cart-claim"], ["--compare-replies"], ["--static-checks"]]
)
def test_do_not_mix_buffered_options_with_line_protocol(tmp_path, args):
    result = subprocess.run(
        [sys.executable, "-B", "-I", "-S", str(_CLI), "--jsonl", *args],
        input=_LINE,
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 2 and not result.stdout and b"private" not in result.stderr
