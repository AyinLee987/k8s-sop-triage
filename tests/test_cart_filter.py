"""Offline controls for the cart log-filter experiment. No upstream files required."""

import json
import re

import pytest

from experiments.business import cart_filter as f


def lines():
    batch = []
    prefixes = (
        "could not retrieve cart: ",
        "failed to get shipping quote: failed to convert currency for shipping cost: ",
        "failed to get shipping quote: ",
        "failed to get shipping quote: ",
    )
    for n in range(1, 6):
        req = {
            "http.req.id": f"example-{n}",
            "http.req.method": "GET",
            "http.req.path": "/cart",
            "session": "viewer",
        }
        events = ["request started", "view user cart"]
        if n != 5:
            events.append("request error")
        for event in [*events, "request complete"]:
            row = {**req, "message": event, "severity": "debug", "timestamp": f.pinned._at(1000 + len(batch))}
            if event == "request complete":
                row.update({"http.resp.took_ms": 4, "http.resp.status": 200 if n == 5 else 500})
            if event == "request error":
                code = "Unimplemented" if n == 4 else "Unavailable"
                row.update(severity="error", error=prefixes[n - 1] + f"rpc error: code = {code} desc = test")
            batch.append(json.dumps(row, sort_keys=True, separators=(",", ":")))
    return batch


def test_failure_ids_and_sites_survive_interleaving():
    batch = lines()
    f._check(batch)
    for mode, order in f._SEQUENCES.items():
        assert sorted(order) == list(range(19))
        for name, expr in f._QUERIES.items():
            # Only patterns defined by this fixture are compiled.
            pos = [i for i in order if re.search(expr, batch[i])]
            assert sorted(pos) == sorted(f._eligible(name))
            for cap in (3, 60):
                shown = pos[-cap:]
                note = f._score((f._ARGS, "\n".join(batch[i] for i in shown), shown))
                expected = []
                if name == "both_events":
                    expected = [1, 2, 3, 4] if cap == 60 else ([4] if mode == "serial" else [])
                if name == "one_id":
                    expected = [4]
                assert note["paired_request_numbers"] == expected


@pytest.mark.parametrize(
    ("i", "field", "value"),
    [
        (0, "message", ""),
        (1, "severity", "panic"),
        (2, "http.resp.status", 500),
        (3, "http.resp.status", 200),
        (4, "session", "other"),
        (17, "http.req.path", "/"),
        (18, "http.req.id", "example-3"),
    ],
)
def test_damaged_log_capture_is_rejected(i, field, value):
    stream = lines()
    stream[i] = json.dumps({**json.loads(stream[i]), field: value})
    with pytest.raises(ValueError):
        f._check(stream)


def test_wrong_rpc_status_or_unrelated_error_cannot_count_as_recovery():
    batch = lines()
    pos = list(f._eligible("one_id"))
    for replacement in (batch[14].replace("Unimplemented", "Unavailable"), batch[10]):
        altered = list(batch)
        altered[14] = replacement
        with pytest.raises(ValueError):
            f._score((f._ARGS, "\n".join(altered[i] for i in pos), pos))


def test_cli_keeps_private_process_errors_out_of_report(tmp_path, monkeypatch, capsys):
    def fail(*_):
        raise ValueError("do not export")

    monkeypatch.setattr(f, "run", fail)
    out = tmp_path / "report.json"
    with pytest.raises(SystemExit):
        f.main(["--source", str(tmp_path), "--holmes", str(tmp_path), "--out", str(out)])
    assert not out.exists() and "do not export" not in capsys.readouterr().err


def test_field_order_can_change_a_text_filter_without_changing_the_event():
    original = lines()[3]
    row = json.loads(original)
    changed = json.dumps({"message": row["message"], **row}, separators=(",", ":"))
    assert json.loads(changed) == row
    expr = f._QUERIES["status_completion"]
    assert re.search(expr, original) and not re.search(expr, changed)
    assert all(re.search(f._QUERIES["both_events"], line) for line in (original, changed))
