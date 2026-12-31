"""Synthetic MCP deliveries for the R370 handoff gate."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from itertools import count
from types import SimpleNamespace

import pytest

from scripts import receipt_gate as g

FRONT = "logs frontend-123abc-abc12"
EARLY = "此前所见 checkoutservice 响应较慢。"
FUTURE = "later response only available after handoff"


@pytest.fixture(autouse=True)
def deterministic(monkeypatch):
    seq = count(1)
    monkeypatch.setattr(
        g, "secrets", SimpleNamespace(token_hex=lambda n: f"{next(seq):0{2 * n}x}")
    )
    monkeypatch.setattr(g, "time", SimpleNamespace(time_ns=count(100).__next__))


def line(method="POST", path="/cart/checkout", message="request complete", request="x"):
    fields = {
        "message": message,
        "http.req.id": request,
        "http.req.method": method,
        "http.req.path": path,
    }
    return "2026-01-01T00:00:00Z " + json.dumps(fields)


def deliver(folder, step, command, data, *, error=False):
    wire = {"command": command.split(), "error": error, "sha": g.sha(data)}
    archive = folder / "observed"
    archive.mkdir(parents=True, exist_ok=True)
    (folder / "transport").mkdir(exist_ok=True)
    g.once(folder / "transport" / f"{step:02}.json", wire)
    if not error:
        index = len(list(archive.glob("*.json"))) + 1
        g.once(archive / f"{index:02}.json", {"data": data, "sha": wire["sha"]})


def trigger(folder, arm, step=1):
    deliver(folder, step, FRONT, line())
    notice = g.issue(folder, arm, step, FRONT, line())
    req = g.read(folder / "issued.json")
    assert (
        req["receipt"] in notice
        and req["digest"] == g.sha(line())
        and req["step"] == step
    )
    assert (g.GUIDE in notice) == (arm == "C")
    return req["receipt"]


def form(receipt, **changes):
    return {
        "receipt": receipt,
        "status": "open",
        "service": "unknown",
        "mechanism": "unknown",
        "next": "resource",
        "quote": "",
        **changes,
    }


def test_tools_identical_until_trigger():
    schema = {
        "inputSchema": {
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        }
    }
    a, b, c = (deepcopy(schema) for _ in range(3))
    assert g.tools("A", a) == [] and a == schema
    tools = g.tools("B", b)
    assert tools == g.tools("C", c) and b == c
    assert b["inputSchema"]["required"] == ["command"]
    assert b["inputSchema"]["properties"]["permit"]["type"] == "string"
    [record] = tools
    assert record["name"] == "record"
    fields = record["inputSchema"]
    assert fields["additionalProperties"] is False and fields["required"] == ["receipt"]
    assert set(fields["properties"]) == {"receipt", "quote", *g.OPTIONS}
    with pytest.raises(ValueError):
        g.tools("X", deepcopy(schema))


def test_original_workflow_never_requires_a_receipt(tmp_path):
    assert g.issue(tmp_path, "A", 1, FRONT, line()) is None
    g.allow(tmp_path, "A", {})
    assert g.submittable(tmp_path)
    with pytest.raises(ValueError):
        g.record(tmp_path, "A", {"receipt": "made-up"})
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "command, body",
    [
        ("logs emailservice-123abc-abc12", line()),
        ("get pods", line()),
        ("logs frontend", line()),
        (FRONT, ""),
        (FRONT, "(no rows)"),
        (FRONT, "prefix invalid\nprefix []"),
        (FRONT, line(message="request started")),
        (FRONT, line(request="")),
        (FRONT, line("GET", "/_healthz")),
        (FRONT, line("GET", "/static/main.css")),
        (FRONT, line("GET", "/cart/checkout")),
        (FRONT, line("GET", "/product/bad")),
    ],
)
def test_unrelated_replies(tmp_path, command, body):
    assert g.issue(tmp_path, "C", 1, command, body) is None
    assert g.submittable(tmp_path) and not (tmp_path / "issued.json").exists()


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/"),
        ("GET", "/cart"),
        ("GET", "/product/AB12345678"),
        ("POST", "/cart"),
        ("POST", "/cart/checkout"),
        ("POST", "/setCurrency"),
        ("POST", "/setCurrency/"),
    ],
)
def test_first_matching_line_of_mixed_response(tmp_path, method, path):
    before = line("GET", "/healthz")
    page = "\n".join((before, line(method, path), line()))
    assert g.issue(tmp_path, "B", 1, FRONT, before) is None
    assert g.issue(tmp_path, "B", 2, FRONT + " server", page)
    request = g.read(tmp_path / "issued.json")
    assert request["step"] == 2 and request["digest"] == g.sha(page)
    assert g.issue(tmp_path, "B", 3, FRONT, line()) is None
    assert g.read(tmp_path / "issued.json") == request


@pytest.mark.parametrize("arm", ["B", "C"])
def test_permit_for_every_subsequent_query(tmp_path, arm):
    g.allow(tmp_path, arm, {})
    with pytest.raises(ValueError):
        g.allow(tmp_path, arm, {"permit": "premature"})
    with pytest.raises(ValueError):
        g.record(tmp_path, arm, {"receipt": "premature"})
    receipt = trigger(tmp_path, arm)
    data = form(receipt) if arm == "C" else {"receipt": receipt}
    for queued in ({}, {"permit": receipt}):
        with pytest.raises(ValueError, match=receipt):
            g.allow(tmp_path, arm, queued)
    for bad in ({**data, "receipt": "wrong"}, {**data, "extra": 0}):
        with pytest.raises(ValueError):
            g.record(tmp_path, arm, bad)
        assert not g.submittable(tmp_path)
    permit = json.loads(g.record(tmp_path, arm, data))["permit"]
    saved = g.read(tmp_path / "registered.json")
    assert saved["form"] == data and saved["citations"] == []
    assert saved["issued"] < saved["at"] and permit == saved["permit"] != receipt
    assert g.submittable(tmp_path)
    for queued in ({}, {"permit": receipt}, {"permit": "bad"}):
        with pytest.raises(ValueError):
            g.allow(tmp_path, arm, queued)
    for _ in range(2):
        g.allow(tmp_path, arm, {"permit": permit})
    assert g.issue(tmp_path, arm, 2, FRONT, line()) is None
    with pytest.raises(ValueError):
        g.record(tmp_path, arm, data)
    assert g.read(tmp_path / "registered.json") == saved


def test_no_cross_session_reuse(tmp_path):
    left, right = tmp_path / "one", tmp_path / "two"
    x, y = trigger(left, "B"), trigger(right, "B")
    assert x != y
    with pytest.raises(ValueError):
        g.record(left, "B", {"receipt": y})
    permit = json.loads(g.record(left, "B", {"receipt": x}))["permit"]
    with pytest.raises(ValueError):
        g.allow(right, "B", {"permit": permit})
    g.record(right, "B", {"receipt": y})
    with pytest.raises(ValueError):
        g.allow(right, "B", {"permit": permit})


def test_overlapping_connection_rejected_without_unlocking_owner(tmp_path):
    def attempt():
        with g.serial(tmp_path):
            pytest.fail("unexpected second entry")

    with ThreadPoolExecutor(max_workers=1) as pool, g.serial(tmp_path):
        assert not g.submittable(tmp_path)
        with pytest.raises(ValueError, match="in flight"):
            pool.submit(attempt).result(timeout=5)
        assert not g.submittable(tmp_path)
    with pytest.raises(RuntimeError), g.serial(tmp_path):
        raise RuntimeError("failed operation")
    assert g.submittable(tmp_path)
    with g.serial(tmp_path):
        receipt = trigger(tmp_path, "B")
    assert not g.submittable(tmp_path)
    with g.serial(tmp_path):
        g.record(tmp_path, "B", {"receipt": receipt})
        assert not g.submittable(tmp_path)
    assert g.submittable(tmp_path)


def test_registration_uses_original_step_numbers_including_errors(tmp_path):
    deliver(tmp_path, 1, "get pods", EARLY)
    deliver(tmp_path, 2, FRONT, "not delivered because of failure", error=True)
    deliver(tmp_path, 3, "get pods", EARLY)
    receipt = trigger(tmp_path, "C", 4)
    for quote in (
        "not delivered because of failure",
        FUTURE,
        EARLY + " " + line(),
        EARLY.replace(" ", ""),
    ):
        with pytest.raises(ValueError):
            g.record(tmp_path, "C", form(receipt, status="interval", quote=quote))
        assert not g.submittable(tmp_path)
    data = form(
        receipt,
        status="confirmed",
        service="checkoutservice",
        mechanism="app",
        quote=EARLY,
        next="emailservice",
    )
    g.record(tmp_path, "C", data)
    assert g.read(tmp_path / "registered.json")["citations"] == [1, 3]


def test_interval_can_quote_the_just_delivered_trigger(tmp_path):
    receipt = trigger(tmp_path, "C")
    g.record(
        tmp_path,
        "C",
        form(receipt, status="interval", quote="request complete", next="none"),
    )
    assert g.read(tmp_path / "registered.json")["citations"] == [1]


@pytest.mark.parametrize(
    "patch",
    [
        {"status": "interval"},
        {"status": "interval", "service": "frontend", "quote": EARLY},
        {"service": "frontend"},
        {"mechanism": "cpu"},
        {"status": "confirmed", "quote": EARLY},
        {"status": "confirmed", "service": "frontend", "mechanism": "network"},
        {"status": "invalid"},
        {"next": "invented_service"},
        {"quote": 123},
        {"quote": "a" * 11},
        {"quote": " " + "a" * 11},
        {"quote": "a" * 241},
    ],
)
def test_invalid_judgments(patch):
    with pytest.raises(ValueError):
        g.validate(
            "C", form("x", **patch), {"receipt": "x"}, {1: EARLY + " " + "a" * 250}
        )


@pytest.mark.parametrize("size", [12, 240])
def test_quote_length_boundaries(size):
    quote = "字" * size
    assert g.validate(
        "C", form("x", status="interval", quote=quote), {"receipt": "x"}, {1: quote}
    ) == [1]


@pytest.mark.parametrize("arm", ["B", "C"])
@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "packet",
        "body",
        "command",
        "order",
        "earlier_trigger",
        "failed_trigger",
        "missing_packet",
        "missing_observation",
        "later_reply",
    ],
)
def test_must_match_the_first_successful_business_delivery(tmp_path, arm, fault):
    deliver(tmp_path, 1, FRONT, line() if fault == "earlier_trigger" else EARLY)
    receipt = trigger(tmp_path, arm, 2)
    earlier = tmp_path / "observed" / "01.json"
    reply = tmp_path / "observed" / "02.json"
    packet = tmp_path / "transport" / "02.json"
    issued = tmp_path / "issued.json"

    def change(file, **fields):
        file.write_text(json.dumps({**g.read(file), **fields}), encoding="utf8")

    if fault == "digest":
        change(issued, digest=g.sha(EARLY))
    elif fault == "packet":
        change(packet, sha=g.sha(EARLY))
    elif fault == "body":
        change(reply, data="modified")
    elif fault == "command":
        change(packet, command=["logs", "cartservice-123abc-abc12"])
    elif fault == "order":
        a, b = earlier.read_bytes(), reply.read_bytes()
        earlier.write_bytes(b)
        reply.write_bytes(a)
    elif fault == "failed_trigger":
        change(packet, error=True)
        reply.unlink()
    elif fault == "missing_packet":
        packet.unlink()
    elif fault == "missing_observation":
        reply.unlink()
    elif fault == "later_reply":
        deliver(tmp_path, 3, "get pods", FUTURE)
    record = form(
        receipt, status="interval", quote=FUTURE if fault == "later_reply" else EARLY
    )
    with pytest.raises(ValueError):
        g.record(tmp_path, arm, record if arm == "C" else {"receipt": receipt})
    assert not g.submittable(tmp_path)
    assert not (tmp_path / "registered.json").exists()
