import json

import pytest

from scripts import exclusion_trigger_eval as trial


def test_hide_log_messages_without_touching_envelope():
    logs = [{"timestamp": 9, "message": 'one "two"'}, {"message": "next", "time": "11"}]
    text = "\n".join(json.dumps(x) for x in logs)
    masked = trial.mask_lines(text)
    assert masked != text and len(masked) == len(text)
    a, b = map(json.loads, masked.splitlines())
    assert a["timestamp"] == 9 and b["time"] == "11"
    assert set(a["message"]) == set(b["message"]) == {"_"}


@pytest.mark.parametrize(
    "text",
    [
        '{"message":null}',
        "{}",
        '{"message":"___"}',
        '{"message":"kept","row":{"message":"nested"}}',
    ],
)
def test_do_not_mask_unverified_body(text):
    with pytest.raises(ValueError):
        trial.mask_lines(text)


def preview(field="not_causes.5.why"):
    return {
        "last": "answer",
        "scope": "fields",
        "turns": 18,
        "checkout_check": {
            "turn": 18,
            "state": "check_only",
            "questions": [{"field": field}] * 2,
        },
    }


def test_zero_based_field_and_binding():
    assert trial.fields(preview(), 6) == [6]
    assert trial.fields({"last": "answer", "scope": "fields"}, 0) == []
    with pytest.raises(ValueError):
        trial.fields(preview(), 5)
    with pytest.raises(ValueError):
        trial.fields({**preview(), "turns": 17}, 6)
    with pytest.raises(ValueError):
        trial.fields(preview("not_causes.05.why"), 6)
    with pytest.raises(ValueError):
        trial.fields(None, 9)


def test_replay_and_trigger_coverage():
    run = trial.h.get(trial.OUTPUT)
    scored = trial.summarize(run, trial.h.get(trial.audit.OUTPUT))
    assert scored["alerted"] == scored["mapped"] == scored["depends"] == 1
    assert scored["case_check"] and not scored["replace"]
    assert scored["allC3"]["hits"] == [4, 12, 14, 17, 19]
    assert scored["allC1"]["lines"] == 141
    assert scored["askedC1"]["hits"] == [12]
    assert scored["askedC1"]["lines"] == 1
    assert not scored["askedA1"]["hits"] and not scored["askedB1"]["hits"]


@pytest.mark.parametrize("kind", ["basis", "control"])
def test_counterexample_fails_gate(kind):
    run = trial.h.get(trial.OUTPUT)
    run[11]["test"][kind]["same"] = kind == "basis"
    assert not trial.summarize(run, trial.h.get(trial.audit.OUTPUT))["case_check"]


def test_stale_pointer():
    run = trial.h.get(trial.OUTPUT)
    snapshot = trial.h.get(trial.audit.OUTPUT)
    with pytest.raises(ValueError):
        trial.summarize(run[1:], snapshot)
    run[11]["groups"] = [0]
    with pytest.raises(ValueError):
        trial.summarize(run, snapshot)
    run[11]["groups"] = [6]
    run[11]["source"] = run[0]["source"]
    with pytest.raises(ValueError):
        trial.summarize(run, snapshot)
