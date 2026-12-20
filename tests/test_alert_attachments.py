"""Only the receiver knows what joined an investigation after its initial alert list."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from test_alert_receiver import ANSWER, OBS, Clock, alert, ar, receiver, resolved

CHECKOUT = "BoutiqueCheckoutSlow"
ERRORS = "BoutiqueServerErrors"
MARKER = "## 接收器补充的告警"


def read(path, name):
    folder = path / name
    return json.loads((folder / "incident.json").read_bytes()), (folder / "report.md").read_text(
        encoding="utf8"
    )


@pytest.mark.parametrize("phase", ["observe", "chat", "write"])
@pytest.mark.parametrize("reverse", [False, True])
def test_attach_while_in_flight_without_restarting_or_changing_the_prompt(
    tmp_path, monkeypatch, phase, reverse
):
    entered, release = Event(), Event()
    calls = []
    first = alert()
    extra = alert(CHECKOUT, "private-new")
    extra["annotations"]["summary"] = "private-label"
    extra["labels"]["untrusted"] = "private-detail"
    batch = [first, extra] if reverse else [extra, first]
    write = ar._write_file

    def pause(step):
        if phase == step:
            entered.set()
            assert release.wait(10)

    def observe(since):
        pause("observe")
        return OBS

    def chat(prompt, system):
        calls.append((prompt, system))
        pause("chat")
        return {"analysis": ANSWER}

    def delay(path, data):
        if path.name == "incident.json":
            pause("write")
        write(path, data)

    clock = Clock()
    rec = receiver(tmp_path, clock, chat)
    rec.observe = observe
    monkeypatch.setattr(ar, "_write_file", delay)
    with ThreadPoolExecutor(max_workers=2) as pool:
        task = pool.submit(rec.handle, {"alerts": [first]}, inline=True)
        try:
            assert entered.wait(5)
            for _ in range(2):
                late = pool.submit(rec.handle, {"alerts": batch})
                assert late.result(timeout=5)[0] == "skip"
        finally:
            release.set()
        status, name = task.result(timeout=5)
    assert status == "start" and rec.gate.today == 1 and not rec._attached
    assert calls == [(ar.build_prompt([first], OBS), "SYSTEM")]
    raw, md = read(tmp_path, name)
    assert raw["analysis"] == ANSWER and CHECKOUT not in json.dumps(raw)
    assert all(s not in md for s in ("private-new", "private-label", "private-detail"))
    assert md.count(MARKER) == md.count(CHECKOUT) == int(phase != "write")
    if phase != "write":
        assert md.index(MARKER) < md.index("## 结论")
        assert "首批告警清单" in md and "当前状态需另查" in md
    else:
        assert md == ar.render_report(raw)
    start, joined, repeat, finish = rec.events_since()
    assert [e["event"] for e in (start, joined, repeat, finish)] == ["start", "skip", "skip", "finish"]
    assert joined["keys"] == [ar.alert_key(extra)] and repeat["keys"] == []
    assert joined["alerts"] == sorted([CHECKOUT, "BoutiqueSlowRequests"])
    assert all("attached" not in e for e in (start, joined, repeat, finish))
    assert finish["root_causes"] and not finish["error"]
    again = receiver(tmp_path, clock, chat)
    assert again.handle({"alerts": [first, extra]}, inline=True)[0] == "skip"
    assert not again._attached and len(calls) == 1 and read(tmp_path, name) == (raw, md)


@pytest.mark.parametrize(
    "extra,expected",
    [
        ([alert(fp="another")], set()),
        ([alert(CHECKOUT, "other"), alert(ERRORS, "other")], set()),
        ([alert(CHECKOUT, "other"), alert("BoutiqueUnknown", "other")], set()),
        ([alert("BoutiqueUnknown", "other")], set()),
        ([alert(CHECKOUT, "other"), alert(CHECKOUT, "other")], {CHECKOUT}),
        ([alert(CHECKOUT, "one"), alert(CHECKOUT, "two"), alert(ERRORS, "three")], {CHECKOUT, ERRORS}),
        ([alert(CHECKOUT, ""), alert(ERRORS, "other")], {CHECKOUT, ERRORS}),
        ([alert(ERRORS, "fp1"), alert(CHECKOUT, "other")], {CHECKOUT}),
    ],
)
def test_only_newly_admitted_keys_and_categories_with_unambiguous_names(tmp_path, extra, expected):
    def chat(*_):
        assert rec.handle({"alerts": [alert(), *extra]})[0] == "skip"
        return {"analysis": ANSWER}

    rec = receiver(tmp_path, Clock(), chat)
    _, name = rec.handle({"alerts": [alert()]}, inline=True)
    raw, md = read(tmp_path, name)
    assert md.count(MARKER) == bool(expected)
    for label in (CHECKOUT, ERRORS, "BoutiqueUnknown"):
        assert md.count(label) == (label in expected)
    assert "BoutiqueUnknown" not in md
    assert raw["analysis"] == ANSWER and rec.gate.today == 1 and not rec._attached


@pytest.mark.parametrize("fail", [None, "skip", "resolved"])
def test_mixed_group_only_the_durable_skip_can_supply_a_hint(tmp_path, monkeypatch, fail):
    clock = Clock()
    first = alert()

    def chat(*_):
        batch = {"alerts": [resolved(first, ar.utc(clock.t)), alert(CHECKOUT, "new")]}
        if fail:
            with pytest.raises(OSError):
                rec.handle(batch)
        else:
            assert rec.handle(batch)[0] == "skip"
        return {"analysis": ANSWER}

    rec = receiver(tmp_path, clock, chat)
    log = rec.log

    def journal(event, **fields):
        if event == fail:
            raise OSError("disk full")
        return log(event, **fields)

    monkeypatch.setattr(rec, "log", journal)
    _, name = rec.handle({"alerts": [first]}, inline=True)
    _, md = read(tmp_path, name)
    assert (MARKER in md) == (fail != "skip")
    assert rec.gate.running is None and not rec._attached
    assert any(e["event"] == "skip" for e in rec.events_since()) == (fail != "skip")


@pytest.mark.parametrize("mode", ["record", "exception", "invalid"])
def test_no_successful_diagnosis_no_handoff(tmp_path, mode):
    def observe(_):
        assert rec.handle({"alerts": [alert(), alert(CHECKOUT, "new")]})[0] == "skip"
        return OBS

    def chat(*_):
        if mode == "exception":
            raise RuntimeError("failed")
        return {"analysis": "not a report"}

    rec = receiver(tmp_path, Clock(), None if mode == "record" else chat)
    rec.observe = observe
    _, name = rec.handle({"alerts": [alert()]}, inline=True)
    raw, md = read(tmp_path, name)
    assert not raw.get("answer") and MARKER not in md
    assert not rec._attached and not rec.gate.running


def test_no_leak_across_incidents_and_late_notifications_do_not_reopen_a_report(tmp_path):
    clock = Clock()
    results = []

    def chat(*_):
        if not results:
            rec.handle({"alerts": [alert(), alert(CHECKOUT, "new")]})
        results.append(True)
        return {"analysis": ANSWER}

    rec = receiver(tmp_path, clock, chat)
    _, old = rec.handle({"alerts": [alert()]}, inline=True)
    original = read(tmp_path, old)
    assert CHECKOUT in original[1]
    group = [alert(), alert(CHECKOUT, "new"), alert(ERRORS, "later")]
    assert rec.handle({"alerts": group})[0] == "skip"
    assert not rec._attached and read(tmp_path, old) == original
    clock.t += 200
    rec.handle({"alerts": [resolved(a, ar.utc(clock.t)) for a in group]})
    clock.t += 20
    status, new = rec.handle({"alerts": [alert(fp="new-incident", start=ar.utc(clock.t))]}, inline=True)
    assert status == "start" and new != old
    assert MARKER not in read(tmp_path, new)[1] and rec.gate.today == len(results) == 2


def test_followup_is_private_and_cannot_change_the_reviewer_inputs_or_receipt(tmp_path):
    from test_alert_review import response

    from scripts import trajectory_review
    from triage.incident_receipt import markdown

    def chat(*_):
        rec.handle({"alerts": [alert(), alert(CHECKOUT, "private-second")]})
        return response()

    rec = receiver(tmp_path, Clock(), chat)
    rec.offline_review = True
    _, name = rec.handle({"alerts": [alert()]}, inline=True)
    folder = tmp_path / name
    raw, md = read(tmp_path, name)
    assert md.count(CHECKOUT) == md.count(MARKER) == 1
    assert trajectory_review.publish_incident(folder) == "exists"
    (packet,) = (folder / "review/packets").glob("*.json")
    (receipt,) = folder.glob("review-*.md")
    assert receipt.name in md
    assert receipt.read_text(encoding="utf8") == markdown(folder, raw, "published")
    for text in (packet.read_text(encoding="utf8"), receipt.read_text(encoding="utf8"), json.dumps(raw)):
        assert CHECKOUT not in text and "private-second" not in text and MARKER not in text
    assert rec.gate.today == 1 and not rec._attached
