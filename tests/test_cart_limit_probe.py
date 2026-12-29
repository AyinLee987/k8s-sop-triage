"""Exercise the self-contained R174 script without a network or cluster."""

import http.client
import json
import threading
import time
from uuid import UUID

import pytest

from experiments.business import cart_limit_probe as probe
from experiments.business import slow_probe

NS = "sop-copy-0567deda1234"
IMAGE = slow_probe.IMAGE
ITEM = b"""<section><h3>Cart (1)</h3>
<div class="row cart-summary-item-row"><div>SKU #OLJCESPC7Z
</div><div>Quantity: 1
</div></div></section>"""
CARDS = b'<section class="recommendations"><a href="/product/OLJCESPC7Z"></a></section>'


@pytest.mark.parametrize("stage", range(1, 9))
def test_reuse_only_the_isolated_pod(stage):
    expected = slow_probe.pod(NS, stage, IMAGE)
    actual = probe.pod(NS, stage, IMAGE)
    code = actual["spec"]["containers"][0]["command"].pop()
    expected["spec"]["containers"][0]["command"].pop()
    assert code.endswith("\n_worker(32, 3737000000)\n")
    assert expected == actual


@pytest.mark.parametrize(
    "args", [("boutique", 2, IMAGE), (NS, 0, IMAGE), (NS, 3, "other")]
)
def test_invalid_scope(args):
    with pytest.raises(ValueError):
        probe.pod(*args)


@pytest.fixture
def run_probe(monkeypatch, capsys):
    sent, sessions, closed = [], set(), []
    now = 0

    class Thread:
        def __init__(self, target, args):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

        def join(self):
            pass

    def sleep(seconds):
        nonlocal now
        now += round(seconds * 1e9)
        if len(closed) == 1:
            now += 100_000_001

    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("frontend", 80, 10)
            self.index = len(closed) + 1
            self.methods = []

        def request(self, method, path, body=None, headers=None):
            nonlocal now
            assert path == "/cart"
            self.methods.append(method)
            if method == "POST":
                assert self.methods == ["POST"]
                sent.append(now)
                assert headers["Content-Type"] == "application/x-www-form-urlencoded"
                assert body == "product_id=OLJCESPC7Z&quantity=1"
                self.cookie = headers["Cookie"]
                self.uid = self.cookie.split("=", 1)[1].split(";")[0]
                assert UUID(self.uid).version == 4 and self.uid not in sessions
                sessions.add(self.uid)
                if self.index == 6:
                    raise TimeoutError("private details")
            else:
                assert self.methods == ["POST", "GET"]
                assert self.index not in (2, 3, 6)
                assert headers == {"Cookie": self.cookie} and body is None
            now += 3_000_000

        def getresponse(self):
            if self.methods[-1] == "POST":
                self.status = 500 if self.index == 3 else 302
            else:
                self.status = 503 if self.index == 4 else 200
            return self

        def getheader(self, key):
            assert key == "Location" and self.status == 302
            return "https://private.invalid/cart" if self.index == 2 else "/cart"

        def read(self):
            nonlocal now
            if self.methods[-1] == "POST":
                now += 7_000_000
                return b""
            now += 297_000_000
            if self.index == 5:
                raise http.client.IncompleteRead(b"private")
            item = {
                7: ITEM.replace(b"OLJCESPC7Z", b"OTHER"),
                8: ITEM.replace(b"Quantity: 1", b"Quantity: 11"),
                9: ITEM.replace(b"Cart (1)", b"Cart (2)"),
                10: ITEM + ITEM,
            }.get(self.index, ITEM)
            cards = {
                11: b"",
                12: b'<section class="recommendations"></section>' + CARDS,
            }.get(self.index, CARDS)
            return (
                item
                + cards
                + b"session-id: "
                + (b"dead" if self.index == 13 else self.uid.encode())
            )

        def close(self):
            closed.append(self.index)

    code = probe.pod(NS, 1, IMAGE)["spec"]["containers"][0]["command"][-1]
    with monkeypatch.context() as patch:
        patch.setattr(http.client, "HTTPConnection", Connection)
        patch.setattr(threading, "Thread", Thread)
        patch.setattr(time, "sleep", sleep)
        patch.setattr(time, "time_ns", lambda: now)
        patch.setattr(time, "monotonic_ns", lambda: now)
        # Execute only the local function source embedded in the manifest.
        exec(compile(code, "<cart probe>", "exec"), {})  # noqa: S102

    out, err = capsys.readouterr()
    assert not err and not any(
        value in out for value in [*sessions, "private", "OLJCESPC7Z", "Cookie"]
    )
    assert closed == list(range(1, 33))
    assert sent == [
        i * 3_737_000_000 + (100_000_001 if i == 1 else 0) for i in range(32)
    ]
    return out.splitlines()


def test_client_timing_errors_and_content(run_probe):
    result = probe.parse(
        "\n".join("2026-12-29T01:02:03.004Z " + line for line in reversed(run_probe))
    )
    assert result["start_utc"] == "1970-01-01T00:00:00.000000Z"
    assert result["end_utc"] == "1970-01-01T00:01:56.157000Z"
    rows = result["rows"]
    assert rows[0] == {
        "seq": 1,
        "late_ns": 0,
        "post_ns": 10_000_000,
        "get_ns": 300_000_000,
        "elapsed_ns": 310_000_000,
        "post": 302,
        "get": 200,
        "item": True,
        "recommendations": True,
        "error": None,
    }
    assert rows[1]["late_ns"] == 100_000_001
    assert [r["error"] for r in rows[1:6]] == [
        "redirect",
        "post",
        "get",
        "request",
        "timeout",
    ]
    assert rows[1]["get_ns"] == 0 and rows[1]["get"] is None
    assert rows[4]["get"] == 200 and not rows[4]["item"]
    assert all(not r["item"] and r["recommendations"] for r in rows[6:10])
    assert all(r["item"] and not r["recommendations"] for r in rows[10:12])
    assert rows[12]["error"] == "session"
    assert all(r["item"] and r["recommendations"] for r in rows[13:])


def test_wall_reversal_is_recorded_only_in_monotonic_mode(run_probe):
    expected = probe.parse("\n".join(run_probe))["rows"]
    row = json.loads(run_probe[28])
    row["start_utc"], row["end_utc"] = row["end_utc"], row["start_utc"]
    run_probe[28] = json.dumps(row)
    raw = "\n".join(reversed(run_probe))
    with pytest.raises(ValueError):
        probe._row(run_probe[28])
    with pytest.raises(ValueError):
        probe.parse(raw)
    assert probe.parse_monotonic(raw) == {
        "rows": expected,
        "duration_ns": 116_157_000_000,
        "wall_reversals": 1,
    }


def test_monotonic_span_uses_earliest_start_and_latest_finish(run_probe):
    # Sequence 2 starts first and sequence 31 finishes last.
    first = json.loads(run_probe[0])
    first["late_ns"] = 5_000_000_000
    run_probe[0] = json.dumps(first)
    slow = json.loads(run_probe[30])
    slow["get_ns"] += 5_000_000_000
    slow["elapsed_ns"] += 5_000_000_000
    run_probe[30] = json.dumps(slow)
    result = probe.parse_monotonic("\n".join(run_probe))
    assert result["duration_ns"] == (30 * 3_737_000_000 + 5_310_000_000) - (
        3_737_000_000 + 100_000_001
    )
    assert result["wall_reversals"] == 0


@pytest.mark.parametrize("parse", [probe.parse, probe.parse_monotonic])
@pytest.mark.parametrize(
    "change",
    [
        {"seq": 2},
        {"seq": True},
        {"get_ns": 0},
        {"post": 307},
        {"post_ns": True},
        {"item": 1},
        {"late_ns": -1},
        {"start_utc": "yesterday"},
        {"end_utc": "2026-02-30T12:00:00.000000Z"},
        {"error": "private"},
        {"extra": "private"},
    ],
)
def test_reject_malformed_rows(run_probe, change, parse):
    run_probe[0] = json.dumps({**json.loads(run_probe[0]), **change})
    with pytest.raises(ValueError) as exc:
        parse("\n".join(run_probe))
    assert "private" not in str(exc.value)


@pytest.mark.parametrize("parse", [probe.parse, probe.parse_monotonic])
def test_missing_rows_and_unexpected_logs(run_probe, parse):
    for bad in [run_probe[:-1], run_probe + ["private"], []]:
        with pytest.raises(ValueError) as exc:
            parse("\n".join(bad))
        assert "private" not in str(exc.value)
