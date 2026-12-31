import json
from copy import deepcopy

import pytest

from scripts import receipt_channel as api
from scripts import receipt_trace as replay


@pytest.fixture
def conversation(tmp_path):
    records = []
    items = [
        "overview",
        "time "
        + json.dumps(
            {
                "message": "request complete",
                "http.req.id": "id",
                "http.req.method": "GET",
                "http.req.path": "/cart",
            }
        ),
        "more recent evidence",
    ]

    def lookup(form):
        body = items[len(records)]
        p = tmp_path / "observed"
        p.mkdir(exist_ok=True)
        row = {"args": form, "data": body, "sha": api.gate.sha(body)}
        api.gate.once(p / f"{len(records) + 1:02d}.json", row)
        records.append(row)
        return body

    def send(method, **args):
        return api.dispatch(tmp_path, "C", {"name": method, "arguments": args}, lookup)

    send("inspect", command="pods")
    send("inspect", command="logs frontend-abcd-zz")
    assert send("inspect", command="events")["isError"]
    issued = api.gate.read(tmp_path / "issued.json")
    assert send("record", receipt=issued["receipt"])["isError"]
    send(
        "record",
        receipt=issued["receipt"],
        service="unknown",
        mechanism="unknown",
        status="interval",
        quote="request complete",
        next="cartservice",
    )
    accepted = api.gate.read(tmp_path / "registered.json")
    send("inspect", command="logs cartservice-aaaa-bbb", permit=accepted["permit"])
    actions = [
        json.loads(line)
        for line in (tmp_path / "registrations.jsonl").read_text().splitlines()
    ]
    stream = []
    for n, row in enumerate(records, 1):
        wire = api.gate.read(tmp_path / "transport" / f"{n:02d}.json")
        stream.append(({"op": row["args"]["command"], "n": n}, wire, row))
    return stream, actions, issued, accepted


def test_registered_next_action_is_after_ack(conversation):
    point = replay.summarize("C", *conversation, submitted=True)
    assert point["trigger"] == 2 and point["after_ok"] == 1
    assert point["statement"]["pages"] == [2] and point["statement"]["next_matches"]
    assert point["rejected_queries"] == point["rejected_receipts"] == 1
    assert point["registered"] and point["first"] == "cartservice"
    assert "permit" not in json.dumps(point)


def test_control_uses_identical_trigger_without_a_receipt(conversation):
    control = replay.summarize("A", conversation[0], [], None, None, submitted=True)
    assert control["trigger"] == 2 and not control["registered"]


def test_no_delivery_cannot_be_a_checkpoint(conversation):
    point = replay.summarize(
        "C", conversation[0][:1], conversation[1][:1], None, None, submitted=False
    )
    assert point["trigger"] is None and point["remaining"] is None


def test_registration_bypass_is_rejected(conversation):
    stream, actions, issued, _ = conversation
    assert not replay.summarize(
        "C", stream[:2], actions[:2], issued, None, submitted=False
    )["registered"]
    with pytest.raises(ValueError):
        replay.summarize("C", stream[:2], actions[:2], issued, None, submitted=True)
    with pytest.raises(ValueError):
        replay.summarize("C", stream, actions, issued, None, submitted=False)


@pytest.mark.parametrize(
    "corrupt",
    [
        "hash",
        "receipt",
        "permit",
        "race",
        "first",
        "citation",
        "action",
        "replay",
        "evidence",
        "notice",
    ],
)
def test_modified_post_hoc_evidence_is_detected(conversation, corrupt):
    stream, actions, issued, registered = deepcopy(conversation)
    if corrupt == "hash":
        issued["digest"] = "1" * 64
    elif corrupt == "receipt":
        registered["form"]["receipt"] = "wrong"
    elif corrupt == "permit":
        actions[-1]["permit"] = None
    elif corrupt == "race":
        actions[-1]["arrived"] = actions[-2]["encoded"] - 1
    elif corrupt == "first":
        issued["step"] = 3
    elif corrupt == "citation":
        registered["citations"] = [3]
    elif corrupt == "action":
        stream[-1][2]["args"]["take"] = 3
    elif corrupt == "replay":
        actions.insert(-1, actions[-2])
    elif corrupt == "notice":
        actions[1]["parts"] = 1
    else:
        stream[1][2]["data"] = "changed"
    with pytest.raises(ValueError):
        replay.summarize("C", stream, actions, issued, registered, submitted=True)
