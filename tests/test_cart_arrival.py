"""Only typed, repeatable synthetic counters may be published."""

import json

import pytest
from test_cart_span import panel

from experiments.business import cart_arrival as a


def capture():
    labels = [
        "paymentservice",
        "recommendationservice",
        "shippingservice",
        "shippingservice",
        "shippingservice",
    ]
    return {
        "Traces": panel(),
        "Registry": labels * 6,
        "Linked": 30,
        "Dropped": 30,
        "Controls": [12, 9, 1, 15, 1],
    }


def test_separate_parent_link_queue_loss_and_service_entry():
    raw = capture()
    report = a.measure(raw)
    assert report["summary"]["linked_headers"] == 30 and report["summary"]["linked_completed_spans"] == 8
    assert report["reference"]["Entered"] == 12
    assert report["callback_controls"]["duplicate_callback"] == 15
    assert report["receivers"] == {"paymentservice": 6, "recommendationservice": 6, "shippingservice": 18}
    assert "traceparent" not in json.dumps(report)


@pytest.mark.parametrize("k", ["Traces", "Registry", "Linked", "Dropped", "Controls", "traceparent"])
def test_unexpected_observations_are_rejected(k):
    data = capture()
    if k == "Traces":
        data[k][15]["End"] = 1
    elif k == "Registry":
        data[k].reverse()
    elif k == "Controls":
        data[k][2] = True
    else:
        data[k] = 30.0
    with pytest.raises(ValueError):
        a.measure(data)


def test_duplicate_callbacks_cannot_be_reported_as_real_calls(monkeypatch, tmp_path):
    runs = []

    def replay(source):
        runs.append(source)
        return capture()

    monkeypatch.setattr(a, "capture", replay)
    out = tmp_path / "report.json"
    argv = ["--source", str(tmp_path), "--out", str(out), "--repeats", "3"]
    a.main(argv)
    data = json.loads(out.read_bytes())
    assert data["summary"]["calls"] == 90 and data["repeats"] == 3
    with pytest.raises(SystemExit):
        a.main(argv)
    assert runs == [tmp_path] * 3
