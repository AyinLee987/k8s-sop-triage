"""Exercise the sample handoff with synthetic webhooks, logs and model responses only."""

import json
from types import SimpleNamespace

import pytest
from test_alert_receiver import OBS, Clock, alert, ar
from test_alert_review import response

import triage
from scripts import trajectory_review

SECRET = "private-request-not-for-export"
MEASUREMENT = {**OBS, "seconds": 178}


@pytest.mark.parametrize("enabled", [False, True])
def test_single_read_only_observer_with_unchanged_poll_settings(monkeypatch, enabled):
    calls = []
    sample = object()

    def collect(kind):
        def fake(logs, since, **options):
            calls.append((kind, logs.k, since, options))
            return (MEASUREMENT, sample) if kind == "sample" else MEASUREMENT

        return fake

    runner = object()
    monkeypatch.setattr(ar, "KubectlRunner", lambda **_: runner)
    monkeypatch.setattr(ar.remediate, "observe", collect("default"))
    monkeypatch.setattr(
        triage, "sample_match", SimpleNamespace(observe=collect("sample")), raising=False
    )
    observe = ar.kubectl_observe("fake", match_sample=True) if enabled else ar.kubectl_observe("fake")
    assert observe("start") == ((MEASUREMENT, sample) if enabled else MEASUREMENT)
    assert calls == [
        (
            "sample" if enabled else "default",
            runner,
            "start",
            {"min_seconds": 15, "max_seconds": 90, "span_from_since": True},
        )
    ]


@pytest.mark.parametrize(
    "review,record_only", [(False, False), (False, True), (True, False), (True, True)]
)
def test_cli_enables_sample_only_for_offline_investigation(tmp_path, monkeypatch, review, record_only):
    selected = []
    fake = tmp_path / "stub"
    fake.touch()
    prompt = tmp_path / "holmes/prompts/system-v3.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("SYSTEM", encoding="utf8")
    args = ["receiver", "--cluster", "lab", "--out", str(tmp_path), "--kubeconfig", str(fake)]
    args += ["--record-only"] if record_only else ["--holmes-url", "fake"]
    if review:
        args.append("--offline-review")
    monkeypatch.setattr(ar.sys, "argv", args)
    monkeypatch.setattr(ar, "REPO", tmp_path)
    monkeypatch.setattr(
        ar, "kubectl_observe", lambda _, *, match_sample=False: selected.append(match_sample)
    )
    monkeypatch.setattr(ar, "holmes_chat", lambda *_: pytest.fail)
    monkeypatch.setattr(
        ar, "ThreadingHTTPServer", lambda *_: SimpleNamespace(serve_forever=lambda: None)
    )
    assert ar.main() == 0
    assert selected == [review and not record_only]


@pytest.mark.parametrize(
    "mode",
    ["sample", "unavailable", "legacy", "disabled", "record_only", "export_failure", "chat_failure"],
)
def test_handoff_occurs_only_after_finish_and_never_retries(tmp_path, monkeypatch, capsys, mode):
    clock = Clock()
    sample = {SECRET: object()}  # Even attempting to serialize the sample must fail the test.
    observations, prompts, publications = [], [], []

    def observe(since):
        observations.append(since)
        if mode == "legacy":
            return MEASUREMENT
        return MEASUREMENT, None if mode == "unavailable" else sample

    def chat(prompt, system):
        prompts.append((prompt, system))
        if mode == "chat_failure":
            raise RuntimeError(SECRET)
        return response()

    rx = ar.Receiver(
        "lab",
        tmp_path,
        ar.Gate(0, 1, clock),
        observe,
        None if mode == "record_only" else chat,
        "SYSTEM",
        clock,
        offline_review=mode != "disabled",
    )

    def publish(folder, **kwargs):
        publications.append(
            (
                folder,
                kwargs,
                rx.gate.running,
                rx.events_since()[-1]["event"],
                (folder / "incident.json").is_file(),
                (folder / "report.md").is_file(),
            )
        )
        if mode == "export_failure":
            raise OSError(SECRET)
        return "published"

    monkeypatch.setattr(trajectory_review, "publish_incident", publish)
    payload = {"alerts": [alert()]}
    decision, incident = rx.handle(payload, inline=True)
    assert decision == "start" and rx.gate.running is None
    assert rx.handle(payload, inline=True)[0] == "skip"
    assert observations == [ar.utc(clock() - 150)]
    folder = tmp_path / incident
    saved = json.loads((folder / "incident.json").read_bytes())
    report = (folder / "report.md").read_text(encoding="utf8")
    assert saved["observed"] == MEASUREMENT and "review_status" not in saved
    assert "最近 178 秒" in report and "150 秒" not in report
    assert saved["prompt"] == ar.build_prompt(payload["alerts"], MEASUREMENT)
    assert prompts == ([] if mode == "record_only" else [(saved["prompt"], "SYSTEM")])
    assert bool(saved.get("error")) == (mode == "chat_failure")
    if mode in ("disabled", "record_only", "chat_failure"):
        assert not publications
    else:
        kwargs = {} if mode in ("legacy", "unavailable") else {"sample": sample}
        assert publications == [(folder, kwargs, None, "finish", True, True)]
        if kwargs:
            assert publications[0][1]["sample"] is sample
    events = rx.events_since()
    assert [e["event"] for e in events] == ["start", "finish", "skip"]
    assert "observed" not in events[1] and "sample" not in events[1]
    console = capsys.readouterr()
    assert ("OSError" in console.err) == (mode == "export_failure")
    assert SECRET not in console.out + console.err + report + json.dumps([saved, prompts, events])
