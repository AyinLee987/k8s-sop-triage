"""One documented source-container restart may be replayed. No general exemption."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from scripts import handoff_live as live
from scripts import handoff_restart as restart


def sample():
    pods = []
    for j in range(15):
        service = "paymentservice" if j == 0 else f"app{j}"
        pods.append(
            {
                "metadata": {
                    "name": service,
                    "uid": str(j),
                    "labels": {"app": service},
                },
                "status": {
                    "phase": "Running",
                    "containerStatuses": [
                        {
                            "name": "worker",
                            "containerID": "c" + str(j),
                            "ready": True,
                            "restartCount": 3,
                        }
                    ],
                },
            }
        )
    prior = restart.h.digest(restart.identity(pods))
    state = pods[0]["status"]["containerStatuses"][0]
    state["lastState"] = {
        "terminated": {
            "containerID": "c0",
            "reason": "OOMKilled",
            "exitCode": 137,
            "finishedAt": datetime.fromtimestamp(120, UTC).isoformat(),
        }
    }
    state.update(containerID="restarted", restartCount=4)
    return pods, prior


def test_one_source_restart():
    pods, prior = sample()
    before = deepcopy(pods)
    current = restart.check(pods, prior, window=(105, 150))
    assert current != prior and pods == before
    assert current == restart.check(pods, prior, window=(105, 150), expected=current)


@pytest.mark.parametrize(
    "issue",
    [
        "other_pod",
        "not_ready",
        "another_cause",
        "outside",
        "counter",
        "other_source",
        "same_id",
    ],
)
def test_not_a_blanket_exception(issue):
    pods, prior = sample()
    window = (105, 150)
    expected = None
    changed = pods[0]["status"]["containerStatuses"][0]
    if issue == "other_pod":
        pods[1]["metadata"]["uid"] = "different"
    if issue == "not_ready":
        pods[2]["status"]["containerStatuses"][0]["ready"] = False
    if issue == "another_cause":
        changed["lastState"]["terminated"]["reason"] = "Unknown"
    if issue == "outside":
        window = (0, 100)
    if issue == "counter":
        changed["restartCount"] = 5
    if issue == "other_source":
        expected = prior
    if issue == "same_id":
        changed["containerID"] = "c0"
    with pytest.raises(ValueError):
        restart.check(pods, prior, window=window, expected=expected)


def test_currency_restart_must_be_selected_explicitly_and_recover_original_identity():
    pods, before = sample()
    pods[0]["metadata"]["labels"]["app"] = "currencyservice"
    with pytest.raises(ValueError):
        restart.check(pods, before, window=(105, 150))
    assert restart.check(
        pods, before, window=(105, 150), service="currencyservice"
    ) == restart.h.digest(restart.identity(pods))
    pods[-1]["metadata"]["uid"] = "changed"
    with pytest.raises(ValueError):
        restart.check(pods, before, window=(105, 150), service="currencyservice")


def test_same_delivery_different_order():
    x = {"command": ["pods"], "sha": "a", "error": False}
    y = {"command": ["events"], "sha": "b", "error": False}
    data = {"A": [x, y], "B": [y, x], "C": [x, y]}
    assert live.delivery(data) == {
        "common": 2,
        "equal_order": False,
        "equal_bag": True,
        "same_number": 0,
    }
    data["B"] = [x, x, y]
    assert not live.delivery(data)["equal_bag"]
    data["B"] = [x, {**y, "error": True}]
    assert live.delivery(data)["common"] == 1
