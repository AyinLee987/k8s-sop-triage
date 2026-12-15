"""Isolated pilot, real frontend monitor against canned calls, never a remote invocation."""

import json
import sys
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_holmes_io
from test_route_snapshot import done, poll

from scripts import holmes_pilot as pilot
from triage import log_assertions, remediate, sample_match
from triage import route_prompt as rp
from triage import route_snapshot as snap
from triage.kube import KubeResult

stub_pilot = test_holmes_io.stub_pilot
FLAG = "--route-counts"
CASE = {"app": "boutique", "bank": 4, "pool": "learn", "split": "dev", "symptom": "test"}
ROWS = [
    done(1, "POST /cart", 1, 302),
    done(2, "GET /cart", 180, 500),
    done(3, "POST /cart", 1000, 302),
    done(4, "POST /setCurrency", 100, 302),
    done(5, "GET /product/MOCK123456", 99),
    done(6, "GET /private-query"),
]
STAMP = "2026-01-01T00:00:00Z"


def record(*, available=True):
    args = poll(*ROWS)
    stats = args[0]
    counts = snap.capture(*args) if available else None
    prompt = pilot.build_prompt(CASE, "boutique", "prod", stats, "v4") + "\n\n" + rp.section(stats, counts)
    return {
        "route_count_mode": rp.MODE,
        "route_counts": counts,
        "prompt": prompt,
        "before": stats,
        "prompt_version": "v4",
    }


def test_fixed_categories_without_identifiers_preserve_column_order():
    data = record()
    snapshot = data["route_counts"]
    assert rp.valid_record(data) and rp.valid_record(json.loads(json.dumps(data, sort_keys=True)))
    section = rp.section(data["before"], snapshot)
    assert "POST /cart | 2 1 1000 0 1 1 1 0 2 0 0 0" in section
    assert "GET /cart | 1 180 180 0 1 1 0 0 0 0 1 1" in section
    assert "GET /product/* | 1" in section and "other | 1" in section
    assert not any(s in section for s in ("MOCK", "private", "2026", "session", "request complete"))
    missing = record(available=False)
    assert rp.valid_record(missing)
    assert "缺失值不能当成零" in missing["prompt"] and rp._COLUMNS not in missing["prompt"]


@pytest.mark.parametrize("key", ["route_count_mode", "route_counts", "prompt", "prompt_version", "before"])
@pytest.mark.parametrize("available", [False, True])
def test_no_silent_missing_fields(key, available):
    obj = record(available=available)
    obj.pop(key)
    assert not rp.valid_record(obj)


@pytest.mark.parametrize(
    "failure", ["version", "format", "append", "repeat", "summary", "counts", "extra", "mode", "wrong_type"]
)
def test_detect_bad_bindings(failure):
    obj = record()
    if failure == "version":
        obj["prompt_version"] = "v3"
    elif failure == "format":
        obj["prompt"] = obj["prompt"].replace("≥180", ">180")
    elif failure == "append":
        obj["prompt"] += "\nmalicious"
    elif failure == "repeat":
        obj["prompt"] = rp.HEADER + "\n" + obj["prompt"]
    elif failure == "summary":
        obj["prompt"] = obj["prompt"].replace("监控看到的用户侧情况", "其他")
    elif failure == "counts":
        obj["route_counts"]["routes"]["POST /cart"]["min_ms"] = 0
    elif failure == "extra":
        obj["route_counts"]["routes"]["GET /private"] = {}
        with pytest.raises(ValueError):
            rp.section(obj["before"], obj["route_counts"])
    elif failure == "mode":
        obj["route_count_mode"] = "unknown"
    else:
        obj["before"]["requests"] = {}
    assert not rp.valid_record(obj)


def collect(polls, *, which=rp.observe, **opts):
    calls = []

    def run(args, timeout):
        lines = polls[len(calls)]
        calls.append((args, timeout))
        return KubeResult(lines is not None, "\n".join(json.dumps(r) for r in (lines or [])))

    secs = 15 * (len(polls) - 1)
    result = which(
        SimpleNamespace(_run=run), STAMP, min_seconds=secs, max_seconds=secs, sleep=lambda _: None, **opts
    )
    assert len(calls) == len(polls)
    return result, calls


def test_observation_and_original_private_index_can_share_final_poll():
    polls = [ROWS[:2], ROWS + [ROWS[0]]]
    saved = deepcopy(polls)
    (stats, sample, counts), calls = collect(polls, keep_sample=True)
    baseline, plain = collect(polls, which=remediate.observe)
    assert stats == baseline and calls == plain and polls == saved
    assert sample.matches(stats) and counts == record()["route_counts"]
    assert sum(row["n"] for row in counts["routes"].values()) == len(ROWS)


@pytest.mark.parametrize(
    "polls", [[None], [[]], [ROWS, [ROWS[0]]], [ROWS, [*ROWS, done(1)]], [[done(8, "GET /", session="")]]]
)
def test_no_extra_read_on_invalid_polls(polls):
    (stats, _, counts), calls = collect(polls)
    assert counts is None
    assert collect(polls, which=remediate.observe) == (stats, calls)


@pytest.mark.parametrize("fail", ["count", "index"])
def test_consumers_fail_independently(fail, monkeypatch, capsys):
    def error(*_):
        raise ValueError("private-message")

    if fail == "count":
        monkeypatch.setattr(snap, "capture", error)
    else:
        monkeypatch.setattr(sample_match, "Sample", error)
    (stats, sample, counts), calls = collect([ROWS], keep_sample=True)
    assert (counts is None) == (fail == "count") and (sample is None) == (fail == "index")
    assert collect([ROWS], which=remediate.observe) == (stats, calls)
    assert "private" not in str(capsys.readouterr())


@pytest.mark.parametrize("options", [[], ["--log-assertions"], ["--sample-dir", "stub"]])
@pytest.mark.parametrize("available", [False, True])
def test_pilot_one_observation_one_call_one_reset(stub_pilot, tmp_path, monkeypatch, options, available):
    [sc] = pilot.load_scenarios()
    sc.update(CASE)
    args = poll(*ROWS)
    seen = []
    commands = []

    def observe(_, since, *, on_sample, **window):
        seen.append(window)
        if available:
            on_sample(*args)
        return args[0]

    def run(cmd, env, out):
        commands.append(cmd)
        return {"result": "complete", "exit": 0}

    path = tmp_path / "one.json"
    if "--sample-dir" in options:
        options = ["--sample-dir", str(tmp_path / "private")]
    monkeypatch.setattr(sys, "argv", ["pilot", sc["id"], FLAG, "--out", str(path), *options])
    monkeypatch.setattr(pilot, "os", SimpleNamespace(environ={}))
    monkeypatch.setattr(remediate, "observe", observe)
    monkeypatch.setattr(pilot.holmes_io, "run_cli", run)
    monkeypatch.setattr(pilot, "holmes_overrides", lambda version: ({}, []))
    monkeypatch.setattr(sample_match, "publish", lambda *a: True)
    assert pilot.main() == 0
    assert stub_pilot == ["verify_healthy", "inject", "confirm", "reset"]
    assert len(seen) == len(commands) == 1
    data = json.loads(path.read_bytes())
    assert rp.valid_record(data)
    assert (data["route_counts"] is not None) == available
    base = pilot.build_prompt(sc, "test", "prod", args[0], "v4")
    if "--log-assertions" in options:
        base += "\n\n" + log_assertions.INSTRUCTION
    cmd = commands[0]
    assert (
        cmd[cmd.index("ask") + 1] == data["prompt"] == base + "\n\n" + rp.section(args[0], data["route_counts"])
    )
    assert FLAG not in cmd and "--custom-toolsets" not in cmd
    assert "private-query" not in data["prompt"] and "MOCK" not in data["prompt"]


@pytest.mark.parametrize(
    "changes",
    [
        {"pool": "test"},
        {"pool": "val"},
        {"bank": 3},
        {"bank": 5},
        {"split": "holdout"},
        {"app": "not-boutique"},
    ],
)
def test_only_learning_scenarios_before_any_action(stub_pilot, monkeypatch, changes):
    [sc] = pilot.load_scenarios()
    sc.update(CASE | changes)
    monkeypatch.setattr(sys, "argv", ["pilot", sc["id"], FLAG, "--allow-test", "--prompt", "v4"])
    monkeypatch.setattr(pilot, "KubectlRunner", lambda **kw: pytest.fail("unexpected cluster setup"))
    with pytest.raises(SystemExit, match=FLAG):
        pilot.main()
    assert stub_pilot == []


@pytest.mark.parametrize(
    "member,bad", [("traffic_scope", "unknown"), ("observation_revision", None), ("checkout_5xx", -1)]
)
def test_even_missing_table_requires_current_observation_contract(member, bad):
    data = record(available=False)
    data["before"][member] = bad
    assert not rp.valid_record(data)


@pytest.mark.parametrize("polls", [[None], [[]], [ROWS, ROWS[:1]]])
def test_failed_or_empty_observation_is_explicitly_unavailable(polls):
    (stats, sample, counts), _ = collect(polls)
    assert sample is None and counts is None
    data = record(available=False)
    data["before"] = stats
    data["prompt"] = (
        pilot.build_prompt(CASE, "boutique", "prod", stats, "v4") + "\n\n" + rp.section(stats, None)
    )
    assert rp.valid_record(data)


def test_5xx_counts_alone_do_not_determine_which_request_was_slow():
    def case(first, second):
        args = poll(
            done(1, "POST /cart", first, 302),
            done(2, "POST /cart", second, 500),
            done(3, "GET /cart", second, 200),
            done(4, "GET /cart", first, 500),
        )
        return args[0], snap.capture(*args)

    left, a = case(250, 1)
    right, b = case(1, 250)
    assert left == right
    assert rp.section(left, a) != rp.section(right, b)
    assert a["routes"]["POST /cart"]["ge180_5xx"] == 0
    assert b["routes"]["POST /cart"]["ge180_5xx"] == 1

    def only_marginals(obj):
        return {k: {key: n for key, n in v.items() if key != "ge180_5xx"} for k, v in obj["routes"].items()}

    assert only_marginals(a) == only_marginals(b)


@pytest.mark.parametrize("key", ["messages", "conversation_history"])
@pytest.mark.parametrize("block", [False, True])
def test_archived_initial_input_must_confirm_the_table_even_when_metadata_is_removed(key, block):
    data = record()
    text = "wrapper\n" + data["prompt"] + "\nend"
    content = [{"type": "text", "text": text}] if block else text
    data[key] = [{"role": "user", "content": content}, {"role": "assistant", "content": "ok"}]
    assert rp.valid_record(data)
    assert rp.marked({key: data[key]})
    assert not rp.marked({key: [{"role": "tool", "content": content}]})
    data[key][0]["content"] = data["prompt"].split(rp.HEADER)[0]
    assert not rp.valid_record(data)
    assert not rp.marked({key: data[key]})
    data[key][0]["content"] = text.replace("≥180", ">180")
    assert not rp.valid_record(data)
    assert rp.marked({key: data[key]})
    data[key][0]["content"] = data["prompt"] + "1"
    assert not rp.valid_record(data)
    data[key][0]["content"] = text + "\n监控看到的用户侧情况：另一批"
    assert not rp.valid_record(data)
    data[key][0]["content"] = text + rp.HEADER
    assert not rp.valid_record(data)
    data[key][0]["content"] = [{"type": "text", "text": text}, {"type": "text", "text": "extra"}]
    assert not rp.valid_record(data)
    assert rp.marked({key: data[key]})
