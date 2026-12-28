"""Coverage, validity and failure paths for the isolated rejection experiment."""

import csv
import json
from types import SimpleNamespace as Obj

import pytest

from experiments.business import rejected_order_pod as pod
from experiments.business.rejected_order_worker import DELAYS, timing
from scripts import rejected_order_run as run


def pair():
    root = Obj(
        kind=2,
        name="hipstershop.CheckoutService/PlaceOrder",
        status=Obj(code=2),
        span_id=b"e" * 8,
        parent_span_id=b"x" * 8,
        start_time_unix_nano=10,
        end_time_unix_nano=110,
    )
    part = Obj(
        kind=3,
        name="hipstershop.PaymentService/Charge",
        status=Obj(code=2),
        span_id=b"f" * 8,
        parent_span_id=root.span_id,
        start_time_unix_nano=42,
        end_time_unix_nano=90,
    )
    tid = "e1" * 16
    args = {
        "tid": tid,
        "parent": root.parent_span_id.hex(),
        "steps": [(0, 0, f"00-{tid}-{part.span_id.hex()}-01")] * 6,
    }
    return args, root, part


def test_pairing_and_status():
    args, root, part = pair()
    assert timing(args, [part, root]) == {"total": 100, "start": 32, "duration": 48}
    for bad in [[root], [root, part, part], [root, root, part]]:
        assert timing(args, bad) == {"invalid": "missing_or_duplicate"}
    part.status.code = 0
    assert timing(args, [part, root]) == {"invalid": "status"}


@pytest.mark.parametrize(
    "key,val,why",
    [
        ("span_id", b"f" * 7 + b"h", "link"),
        ("parent_span_id", b"a" * 8, "link"),
        ("start_time_unix_nano", 9, "clock"),
        ("start_time_unix_nano", 91, "clock"),
        ("end_time_unix_nano", 111, "clock"),
    ],
)
def test_clock_and_identity(key, val, why):
    args, root, part = pair()
    setattr(part, key, val)
    assert timing(args, [part, root]) == {"invalid": why}


def test_loopback_reader():
    ns, p = pod.render("sop-trace-1234abcd1234", 2)
    assert (
        ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    )
    spec = p["spec"]
    assert not spec["automountServiceAccountToken"] and spec["restartPolicy"] == "Never"
    assert spec["dnsConfig"]["nameservers"] == ["127.0.0.1"]
    server, reader = spec["containers"]
    for item in (server, reader):
        assert (
            item["imagePullPolicy"] == "Never"
            and item["securityContext"]["readOnlyRootFilesystem"]
        )
    assert server["image"] == pod.IMAGE
    targets = [e["value"] for e in server["env"] if e["name"].endswith("_ADDR")]
    assert sorted(targets) == ["127.0.0.1:13550"] * 6 + ["127.0.0.1:14317"]
    assert json.loads(reader["command"][-1]) == pod.plan(2) != pod.plan(1)
    for rep in (1, 2):
        for i in (0, 6, 12):
            assert sorted(pod.plan(rep)[i : i + 6]) == sorted(DELAYS)
    with pytest.raises(ValueError):
        pod.render("boutique", 1)
    with pytest.raises(ValueError):
        pod.plan(3)


def test_independent_reference_and_invalid_spans():
    sample = {
        "case": "quick",
        "upper": 105,
        "points": [[2, 3], [4, 6], [8, 9], [11, 20], [38, 39], [44, 89]],
        "invalid": "link",
    }
    row = run.convert(1, 7, "quick", sample)
    assert (row["pre_lower"], row["pre_upper"], row["end_lower"]) == (37, 44, 87)
    assert row["reference"] == "fast" and all(row[k] == "invalid" for k in run.PHASES)
    with pytest.raises(ValueError):
        run.convert(1, 7, "quick", {**sample, "upper": 88})
    with pytest.raises(ValueError):
        run.convert(1, 7, "split", {**sample, "case": "split"})
    with pytest.raises(ValueError):
        run.convert(1, 7, "quick", {**sample, "total": 95})


def test_replay():
    with run.DATA.open(encoding="utf8") as f:
        rows = list(csv.DictReader(f))
    summary = list(run.replay(rows))[-1]
    assert summary["reference"] == {"fast": 6, "before": 18, "during": 12}
    assert [summary[k].get("correct") for k in run.PHASES] == [6, 12, 24, 36]
    for r in rows:
        assert int(r["pre_lower"]) <= int(r["start"]) <= int(r["pre_upper"])
        assert (
            int(r["end_lower"])
            <= int(r["start"]) + int(r["duration"])
            <= int(r["total"])
            <= int(r["upper"])
        )
    rows[0]["reference"] = "fast"
    with pytest.raises(ValueError):
        list(run.replay(rows))
    with pytest.raises(ValueError):
        list(run.replay(rows[1:]))
