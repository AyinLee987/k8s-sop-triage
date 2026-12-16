"""Independent controls for the dial-time routing and frontend evidence comparison."""

import json
from copy import deepcopy

import pytest

from experiments.business import cart_connection as lab


def panel():
    peers = {
        "S": ("shippingservice", 1, 1),
        "P": ("paymentservice", 0, 0),
        "R": ("recommendationservice", 0, 0),
        "I": ("shippingservice", 1, 0),
        "H": ("shippingservice", 1, 1),
    }
    groups = []
    for a, b in ("SS", "PP", "PS", "SP", "RS", "IS", "HS"):
        rows = []
        for peer, client in zip((a, a, b, a), ("warm", "old", "new", "old"), strict=True):
            svc, admitted, entered = peers[peer]
            ok = peer == "S"
            methods = ["GetSupportedCurrencies", "GetCart", "ListRecommendations", "GetQuote"]
            if ok:
                methods.append("Convert")
            rows.append(
                {
                    "client": client,
                    "configured": int(a != b and client != "warm"),
                    "receiver": int(a != peer),
                    "registered": svc,
                    "dials": int(client != "old"),
                    "streams": 1,
                    "admitted": admitted,
                    "entered": entered,
                    "http": 200 if ok else 500,
                    "error": ""
                    if ok
                    else "failed to get shipping quote: rpc error: code = Unimplemented desc = unknown service hipstershop.ShippingService",
                    "rpcs": [
                        {"method": name, "status": "Unimplemented" if name == "GetQuote" and not ok else "OK"}
                        for name in methods
                    ],
                }
            )
        groups.append(rows)
    return groups


def test_routing_and_entry_observations_all_required():
    data = panel()
    original = deepcopy(data)
    report = lab.measure(data)
    assert data == original
    assert report["summary"] == {
        "sequences": 7,
        "requests": 28,
        "dial_attempts": 14,
        "streams": 28,
        "old_after_switch": 10,
        "shared_failure_recovery": 4,
    }
    assert report["same_client_after_switch"] == ["payment", "recommendation", "interceptor", "handler"]
    signatures = [[r["http"] for r in c["after_switch"]] for c in report["cases"]]
    assert signatures.count([500, 200, 500]) == 4
    assert signatures.count([200, 500, 200]) == 1
    assert "hipstershop" not in json.dumps(report)


@pytest.mark.parametrize(
    ("case", "index", "key", "value"),
    [
        (0, 0, "streams", True),
        (0, 1, "dials", 1),
        (1, 2, "receiver", 1),
        (1, 3, "configured", 1),
        (2, 1, "error", "other"),
        (2, 2, "entered", 0),
        (2, 3, "client", "new"),
        (2, 2, "dials", 0),
        (3, 1, "registered", "paymentservice"),
        (3, 2, "http", 200),
        (4, 1, "streams", 2),
        (5, 1, "admitted", 0),
        (5, 3, "entered", 1),
        (6, 1, "entered", 0),
        (6, 0, "rpcs", []),
        (6, 3, "payload", "private"),
    ],
)
def test_modified_replays_are_not_authority(case, index, key, value):
    data = panel()
    data[case][index][key] = value
    with pytest.raises(ValueError):
        lab.measure(data)


def test_repetitions_do_not_inflate_counts_or_overwrite_files(monkeypatch, tmp_path, capsys):
    attempts = []

    def replay(path):
        attempts.append(path)
        return panel()

    monkeypatch.setattr(lab, "capture", replay)
    out = tmp_path / "report.json"
    args = ["--source", str(tmp_path), "--out", str(out), "--repeats", "3"]
    lab.main(args)
    original = out.read_bytes()
    assert attempts == [tmp_path] * 3
    assert json.loads(original)["summary"]["requests"] == 28
    with pytest.raises(SystemExit):
        lab.main(args)
    assert len(attempts) == 3 and out.read_bytes() == original
    assert "private" not in capsys.readouterr().err


def test_nonrepeatable_capture_stops_before_writing(monkeypatch, tmp_path):
    rows = panel()
    copies = iter([rows, rows[:-1]])
    monkeypatch.setattr(lab, "capture", lambda source: next(copies))
    out = tmp_path / "report.json"
    with pytest.raises(SystemExit):
        lab.main(["--source", str(tmp_path), "--out", str(out), "--repeats", "2"])
    assert not out.exists()
