"""Anonymized capture, malformed witnesses, and timing controls."""

from types import SimpleNamespace as Obj

import pytest

from experiments.business import recommendation_probe_worker as w
from scripts import recommendation_probe as r


def test_success():
    batch = r.read()
    assert batch["result"] == {
        "result": "complete",
        "rows": 25,
        "batches": 2,
        "foreign": 0,
    }
    assert sum(len(x["spans"]) for x in batch["data"]) == 50
    for x in batch["data"]:
        x["spans"].reverse()
    report = r.evaluate(batch)
    assert report["linked"] == report["business"] == 24
    assert report["matches"] == {"total": 6, "server": 24, "client": 24, "nested": 24}
    assert report["medians_ms"]["160+0"] == [163.373, 161.416, 161.212]


@pytest.mark.parametrize(
    "case",
    [
        "client",
        "server",
        "copy",
        "swap",
        "trace",
        "flags",
        "receipt",
        "bad",
        "kind",
        "parent",
        "collide",
        "empty",
        "outside",
        "gateway",
        "fail",
    ],
)
def test_must_have_received_both_sides(case):
    batch = r.read()
    row = batch["data"][1]
    spans = row["spans"]
    s, c = sorted(spans, key=lambda z: z["kind"])
    if case == "client":
        spans.remove(c)
    if case == "server":
        spans.remove(s)
    if case == "copy":
        spans.append(c)
    if case == "swap":
        c["parent"] = row["parent"]
    if case == "trace":
        row["catalog"][0]["trace"] = 0
    if case == "flags":
        row["catalog"][0]["sampled"] = False
    if case == "receipt":
        row["catalog"][0]["parent"] = s["id"]
    if case == "bad":
        c["ok"] = False
    if case == "kind":
        s["kind"] = 3
    if case == "parent":
        s["parent"] = 1001
    if case == "collide":
        s["id"] = c["parent"] = row["parent"]
    if case == "empty":
        s["id"] = c["parent"] = 0
    if case == "outside":
        c["end"] = s["end"] + 1
    if case == "gateway":
        row["gateway"] = []
    if case == "fail":
        row["ok"] = False
    assert r.elapsed(row) is None
    assert r.evaluate(batch)["linked"] == 23


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "image",
        "plan",
        "batch",
        "preflight",
        "timing",
        "over",
        "order",
        "reused",
    ],
)
def test_experiment_contract(case):
    batch = r.read()
    rows = batch["data"]
    if case == "missing":
        rows.pop()
    if case == "image":
        batch["image"] = "image:v0.10.3"
    if case == "plan":
        rows[1]["inside"] = 1
    if case == "batch":
        rows[1]["spans"][0]["batch"] = 3
    if case == "preflight":
        rows[0]["ok"] = False
    if case == "timing":
        rows[1]["catalog"][0]["sleep"] = 0
    if case == "over":
        rows[1]["gateway"][0]["sleep"] = rows[1]["elapsed"]
    if case == "order":
        rows[1], rows[2] = rows[2], rows[1]
    if case == "reused":
        srv = next(s for s in rows[1]["spans"] if s["kind"] == 2)
        rows[1]["parent"] = srv["parent"] = rows[0]["parent"]
    with pytest.raises(ValueError):
        r.evaluate(batch)


def test_abstain():
    assert list(
        map(r.band, (-1, 0, 30 * r.NS, 30 * r.NS + 1, 60 * r.NS - 1, 60 * r.NS))
    ) == [None, False, False, None, None, True]
    assert r.views((80 * r.NS, 90 * r.NS, 95 * r.NS))["nested"] == (True, None, None)
    assert r.views((160 * r.NS, 160 * r.NS, 0))["nested"] == (False, True, False)


@pytest.mark.parametrize(
    "sample",
    [
        "00-" + "b" * 32 + "-" + "a" * 16 + "-01",
        "",
        "bad",
        "00-" + "a" * 32 + "-" + "b" * 16 + "-00",
    ],
)
def test_parent(sample):
    c = Obj(invocation_metadata=lambda: [("traceparent", sample)])
    assert w.read_parent(c)[2] == sample.endswith("01")
    c.invocation_metadata = lambda: [("traceparent", sample)] * 2
    assert not w.read_parent(c)[2]


@pytest.mark.parametrize("kind,method,service", [(2, w.ASK, w.REC), (3, w.LIST, w.CAT)])
def test_wire_contract(kind, method, service):
    attrs = [
        Obj(key="rpc.method", value=Obj(string_value=method)),
        Obj(key="rpc.service", value=Obj(string_value=service)),
        Obj(key="rpc.system", value=Obj(string_value="grpc")),
        Obj(
            key="rpc.grpc.status_code",
            value=Obj(WhichOneof=lambda _k: "int_value", int_value=0),
        ),
    ]
    s = Obj(
        kind=kind,
        name=f"/{service}/{method}",
        attributes=attrs,
        status=Obj(code=0),
        start_time_unix_nano=10,
        end_time_unix_nano=11,
    )
    assert w.span_valid(s)
    s.status.code = 2
    assert not w.span_valid(s)
    s.status.code = 0
    attrs[-1].value.int_value = 14
    assert not w.span_valid(s)
    attrs.pop()
    assert not w.span_valid(s)
