import json

import pytest

from scripts import progress_channel as score

fixture = score.server


def setup_case(arm="C"):
    config = {
        "pod": "paymentservice-xyz",
        "ms": 26,
        "id": "abc123",
        "scene": "metric",
        "arm": arm,
    }
    info = {
        "started": 0,
        "finished": 5,
        "usages": [],
        "returncode": 0,
        "timeout": False,
        "other": [],
        "issues": [],
    }
    events = []
    for i, cmd in enumerate((fixture.FIRST, "logs " + config["pod"])):
        form = {"command": cmd}
        blocks = fixture.reply(config, "inspect", form)
        events.append(
            {
                "name": "inspect",
                "args": form,
                "arrival": (1 + 2 * i) * 10**9,
                "encoded": (2 + 2 * i) * 10**9,
                "blocks": [fixture.sha(t) for t in blocks],
            }
        )
    text = {"id": config["id"]}
    if arm == "C":
        text.update(
            status="interval",
            service="unknown",
            mechanism="unknown",
            quote=fixture.BASE,
            next="paymentservice",
        )
    return (
        config,
        events,
        [{"note": json.dumps(text), "time": 2.25}],
        info,
        "耗时 26 毫秒",
    )


def test_first_response_contains_the_only_initial_identifiers():
    config, events, *_ = setup_case()
    page, notice = fixture.reply(config, "inspect", events[0]["args"])
    assert config["pod"] in page and config["pod"] not in fixture.TASK
    assert config["id"] in notice and config["id"] not in page + fixture.TASK
    assert fixture.reply(config, "inspect", events[1]["args"])
    assert not fixture.reply(config, "record", {"id": config["id"]})


@pytest.mark.parametrize("arm", ["B", "C"])
def test_normal_event_order(arm):
    row = score.summary(*setup_case(arm))
    assert row["passed"] and row["gaps_s"] == [0.25, 0.75]


@pytest.mark.parametrize(
    "at,expected", [(2.0, "early"), (2.994, "ordered"), (2.995, "late"), (3.3, "late")]
)
def test_receipt_margin(at, expected):
    c, w, n, m, a = setup_case()
    n[0]["time"] = at
    assert score.summary(c, w, n, m, a)["order"] == expected


def test_unobserved_or_wrong_target_is_retained():
    c, w, n, m, a = setup_case()
    assert score.summary(c, w, [], m, a)["order"] == "not_seen"
    assert score.summary(c, w, n + n, m, a)["order"] == "duplicate"
    assert score.summary(c, w[:1], n, m, a)["order"] == "no_next"
    assert not score.summary(c, w, n, m, "耗时 126 ms")["passed"]
    w[1]["args"] = {"command": "logs not-seen"}
    w[1]["blocks"] = []
    assert not score.summary(c, w, n, m, a)["passed"]


def test_open_can_omit_evidence_but_cannot_assign_blame():
    c, _, n, _, _ = setup_case()
    form = json.loads(n[0]["note"])
    form["quote"] = "not a real observation"
    assert score.parse(c, json.dumps(form)) is None
    form.update(status="open", quote="")
    assert score.parse(c, json.dumps(form))["status"] == "open"
    form["service"] = "paymentservice"
    assert score.parse(c, json.dumps(form)) is None
