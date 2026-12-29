"""Exercise the R184 image command and log join entirely in memory."""

import http.client
import json
import threading
import time
from uuid import UUID

import pytest

from experiments.business import ads_probe as probe
from experiments.business import slow_probe

NS = "sop-copy-0123456789ab"
TOKEN = "123456abcdef"
NAME = "ads-pilot"
HOME = b'<div class="hot-product-card"><a href="/product/OLJCESPC7Z">Product</a></div>'
DETAIL = b'<div class="h-product container"><input type="hidden" name="product_id" value="OLJCESPC7Z" /></div>'
AD = b'<div class="ad"><strong>Ad</strong>\n  <a href="/product/P" rel="nofollow">Summer deal</a></div>'
PREFIX = "2026-12-29T01:02:03.456789100Z "


def test_restrict_image_and_pod():
    expected = slow_probe.pod(NS, 1, slow_probe.IMAGE)
    expected["metadata"]["name"] = NAME
    expected["metadata"]["labels"]["app"] = NAME
    expected["spec"]["containers"][0]["name"] = NAME
    expected["spec"]["activeDeadlineSeconds"] = 1090
    result = probe.pod(NS, NAME, TOKEN, 1000)
    code = result["spec"]["containers"][0]["command"].pop()
    expected["spec"]["containers"][0]["command"].pop()
    assert result == expected
    assert code.endswith(f"_worker('{TOKEN}', 1000, 1000000000, '{probe.PRODUCT}')\n")


@pytest.mark.parametrize(
    "args",
    [
        ("boutique", NAME, TOKEN, 1),
        (NS, "ads-pilot-", TOKEN, 1),
        (NS, "frontend", TOKEN, 1),
        (NS, NAME, TOKEN + "'", 1),
        (NS, NAME, TOKEN, False),
        (NS, NAME, TOKEN, 3601),
    ],
)
def test_invalid_scope(args):
    with pytest.raises(ValueError):
        probe.pod(*args)


@pytest.fixture
def simulate(monkeypatch, capsys):
    sent = []
    closed = []
    now = 0

    class Thread:
        def __init__(self, target, args):
            self.target = target
            self.args = args

        def start(self):
            self.target(*self.args)

        def join(self):
            assert len(sent) == len(closed)

    def sleep(delay):
        nonlocal now
        now += round(delay * 1e9)

    class Connection:
        status = 200

        def __init__(self, host, port, timeout):
            assert host in ("frontend-a", "frontend-b") and port == 80 and timeout == 5
            self.side = host[-1].upper()

        def request(self, method, path, headers):
            assert method == "GET" and path in ("/", probe.PRODUCT)
            session = headers["Cookie"].split("=")[1].split(";")[0]
            assert UUID(session).version == 4
            sent.append((self.side, path, session, now))

        def getresponse(self):
            return self

        def read(self):
            nonlocal now
            now += 10_000
            value = responses[len(sent) - 1]
            if isinstance(value, Exception):
                raise value
            return value

        def close(self):
            closed.append(self.side)

    monkeypatch.setattr(threading, "Thread", Thread)
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    responses = []

    def execute(values):
        responses.extend(values)
        command = probe.pod(NS, NAME, TOKEN, len(values) // 2)["spec"]["containers"][0][
            "command"
        ]
        exec(command[-1], {})  # noqa: S102 - locally generated probe, HTTP mocked.
        assert len(closed) == len(values)
        return sent, capsys.readouterr().out

    return execute


def test_client_schedule_and_content(simulate):
    sent, log = simulate(
        [
            HOME,
            HOME,
            DETAIL + AD,
            DETAIL + b'<div class="ad"></div>',
            b"",
            HOME,
            DETAIL + AD.replace(b"Summer deal", b" &nbsp; "),
            DETAIL + AD.replace(b"/product/P", b""),
        ]
    )
    assert "".join(x[0] for x in sent) == "ABABBABA"
    assert len({s for _, _, s, _ in sent}) == 8
    assert [x[1] for x in sent] == ["/", "/", probe.PRODUCT, probe.PRODUCT] * 2
    assert [x[-1] for x in sent[::2]] == [i * probe.PERIOD_NS for i in range(4)]
    rows = probe.parse(log, TOKEN, 4)
    assert len(rows) == 8
    assert {k for k, r in rows.items() if r["ad"]} == {(2, "A")}
    assert {k for k, r in rows.items() if not r["main"]} == {(3, "B")}
    assert all(row["status"] == 200 for row in rows.values())
    assert b"Summer deal" not in log.encode()


def test_client_failure_has_no_private_content(simulate):
    _, log = simulate([TimeoutError("sensitive"), HOME])
    assert "sensitive" not in log
    row = probe.parse(log, TOKEN, 1)[1, "A"]
    assert row["status"] == 0 and not row["ad"] and not row["main"]


def fixture():
    clients = []
    front = {"A": [], "B": []}
    for i in (1, 2):
        for side in "AB":
            session = probe._session(TOKEN, i, side)
            clients.append(
                {
                    "session": session,
                    "seq": i,
                    "side": side,
                    "late_ns": 0,
                    "elapsed_ns": 200_300_000,
                    "status": 200,
                    "main": True,
                    "ad": i == 2 and side == "A",
                }
            )
            req = {
                "session": session,
                "http.req.id": side + str(i),
                "http.req.method": "GET",
                "http.req.path": "/" if i == 1 else probe.PRODUCT,
            }
            front[side].append({**req, "message": "request started"})
            if side == "B":
                front[side].append({**req, "message": "failed to retrieve ads"})
            front[side].append(
                {
                    **req,
                    "message": "request complete",
                    "http.resp.status": 200,
                    "http.resp.took_ms": i,
                }
            )
    return clients, front


def lines(rows):
    return "\n".join(PREFIX + json.dumps(row) for row in rows)


def logs(front):
    return {key: "startup\n" + lines(rows) for key, rows in front.items()}


def test_join_interleaved_and_unrelated():
    clients, front = fixture()
    front["B"].insert(1, front["B"].pop(3))
    front["A"].append(
        {
            "session": "other",
            "message": "failed to retrieve ads",
            "http.req.id": "other",
        }
    )
    assert len(probe.parse(lines(clients[:1]), TOKEN, 2)) == 1
    table = probe.join(lines(clients[::-1]), logs(front), TOKEN, 2)
    assert table == [
        [
            [0, 200300000, 200, True, False, 1, False],
            [0, 200300000, 200, True, False, 1, True],
        ],
        [
            [0, 200300000, 200, True, True, 2, False],
            [0, 200300000, 200, True, False, 2, True],
        ],
    ]
    assert TOKEN not in json.dumps(table)


@pytest.mark.parametrize(
    "field,bad",
    [
        ("session", "sensitive"),
        ("seq", True),
        ("seq", 0),
        ("side", "C"),
        ("status", 0),
        ("side", "B"),
        ("late_ns", -1),
        ("elapsed_ns", 0),
        ("elapsed_ns", True),
        ("main", 1),
        ("ad", "yes"),
        ("unexpected", None),
    ],
)
def test_malformed_client(field, bad):
    clients, _ = fixture()
    clients[0][field] = bad
    with pytest.raises(ValueError, match="invalid paired") as err:
        probe.parse(lines(clients), TOKEN, 2)
    assert "sensitive" not in str(err.value)


@pytest.mark.parametrize(
    "field,bad",
    [
        ("http.req.id", "A1"),
        ("http.req.id", ""),
        ("http.req.method", "POST"),
        ("http.req.path", probe.PRODUCT),
        ("session", "other"),
        ("message", "failed to retrieve ads"),
        ("http.resp.status", 500),
        ("http.resp.took_ms", -1),
        ("http.resp.took_ms", True),
    ],
)
def test_corrupted_front_completion(field, bad):
    clients, front = fixture()
    front["B"][2][field] = bad
    with pytest.raises(ValueError):
        probe.join(lines(clients), logs(front), TOKEN, 2)


def test_duplicates_misses_and_cross_frontend():
    clients, front = fixture()
    for data in (clients[:-1], clients + [clients[0]]):
        with pytest.raises(ValueError):
            probe.join(lines(data), logs(front), TOKEN, 2)
    for bad in (
        {"A": front["B"], "B": front["A"]},
        {**front, "B": front["B"][1:]},
        {**front, "B": front["B"][:-1]},
        {**front, "B": [front["B"][0]] + front["B"]},
        {**front, "A": front["A"] + [front["A"][-1]]},
        {**front, "B": front["B"][:2] + front["B"][1:]},
        {**front, "A": front["A"] + [front["B"][1]]},
    ):
        with pytest.raises(ValueError):
            probe.join(lines(clients), logs(bad), TOKEN, 2)


def test_bad_json_not_exposed():
    for line in ('{"secret":"sensitive"', '{"secret":"sensitive","secret":true}'):
        with pytest.raises(ValueError) as err:
            probe.parse(line, TOKEN, 1)
        assert "sensitive" not in str(err.value)
