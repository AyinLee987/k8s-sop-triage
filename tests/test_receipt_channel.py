import json

import pytest

from scripts import receipt_channel as channel
from scripts import receipt_gate as gate


@pytest.mark.parametrize("arm", ["B", "C"])
def test_queued_read_never_runs_and_cannot_steal_a_permit(tmp_path, arm):
    log = "time " + json.dumps(
        {
            "message": "request complete",
            "http.req.id": "id",
            "http.req.method": "POST",
            "http.req.path": "/cart/checkout",
        }
    )
    requests = []

    def read(form):
        assert "permit" not in form
        requests.append(form)
        seat = tmp_path / "observed"
        seat.mkdir(exist_ok=True)
        gate.once(
            seat / f"{len(requests):02d}.json", {"data": log, "sha": gate.sha(log)}
        )
        return log

    def send(method="inspect", **args):
        return channel.dispatch(
            tmp_path, arm, {"name": method, "arguments": args}, read
        )

    trigger = send(command="logs frontend-abcde-xyz")
    assert len(trigger["content"]) == 2 and trigger["content"][0]["text"] == log
    receipt = gate.read(tmp_path / "issued.json")["receipt"]
    assert receipt in trigger["content"][1]["text"]
    assert send(command="events")["isError"]
    assert not gate.submittable(tmp_path)
    assert send("record", receipt="wrong")["isError"]
    fields = (
        {}
        if arm == "B"
        else {
            "service": "unknown",
            "mechanism": "unknown",
            "status": "interval",
            "quote": "request complete",
            "next": "frontend",
        }
    )
    accepted = send("record", receipt=receipt, **fields)
    permit = json.loads(accepted["content"][0]["text"])["permit"]
    assert gate.submittable(tmp_path) and permit != receipt
    assert send("record", receipt=receipt, **fields)["isError"]
    assert send(command="events", permit=receipt)["isError"]
    assert not send(command="events", permit=permit)["isError"]
    assert len(requests) == 2
    rows = [
        json.loads(s)
        for s in (tmp_path / "registrations.jsonl").read_text().splitlines()
    ]
    assert [v["index"] for v in rows] == [1, None, None, None, None, None, 2]
    assert rows[3]["encoded"] <= rows[-1]["arrived"]
    assert rows[-1]["permit"] == gate.sha(permit)


def test_untriggered_read_error_keeps_its_place(tmp_path):
    def fails(_):
        raise ValueError("Not found")

    result = channel.dispatch(
        tmp_path,
        "C",
        {"name": "inspect", "arguments": {"command": "logs frontend-foo-bar"}},
        fails,
    )
    assert result["isError"] and result["content"][0]["text"] == "Not found"
    assert not (tmp_path / "issued.json").exists()
    assert gate.read(tmp_path / "transport" / "01.json")["error"]
