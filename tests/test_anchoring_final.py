"""Synthetic, offline regression checks for complete anchoring diagnoses and review gates."""

import json
import sys
from hashlib import sha256
from types import SimpleNamespace

import pytest
import test_pilot_failures

from scripts import anchoring_pilot as anchor

offline_lab = test_pilot_failures.lab
FENCE = chr(96) * 3
INITIAL = {"root_causes": [{"object": "frontend", "cause": "synthetic cause"}]}
FIRST = {"result": json.dumps(INITIAL), "total_tokens": 10}
ENTITY = {
    "object": "cart",
    "independent_cause": True,
    "mechanism": "config",
    "reasoning": "r",
    "evidence": "e",
}
M6 = {"entities": [ENTITY], "propagations": [], "symptoms_explained": []}


def fence(text):
    return f"{FENCE}json\n{text}\n{FENCE}"


EXAMPLE = fence(FIRST["result"])


@pytest.mark.parametrize(
    "tail",
    [
        FENCE + 'json\n{"root_causes":',
        fence('{"root_causes":['),
        fence('{"root_causes":[],"root_causes":[]}'),
        fence('{"root_causes":[{"object":"first","object":"last","cause":"x"}]}'),
        fence('{"root_causes":[],"score":NaN}'),
        "This was an example.",
    ],
)
def test_last_object_is_required_even_for_prompt_helpers(tail):
    report = EXAMPLE + "\n" + tail
    assert anchor.last_json(report) is None
    with pytest.raises(ValueError, match="first diagnosis"):
        anchor.second_prompt({}, "sandbox", {}, report, "review", "review")
    with pytest.raises(ValueError, match="first diagnosis"):
        anchor.recheck_prompt({}, "sandbox", {}, report)


@pytest.mark.parametrize("arm", ["base", "m2", "m5", "re", "m6"])
@pytest.mark.parametrize(
    "tail",
    [
        FENCE + 'json\n{"root_causes":',
        fence('{"root_causes":[],"root_causes":[]}'),
        fence('{"actions":[]}'),
        fence('{"root_causes":[null]}'),
        fence('{"root_causes":[{"object":"frontend","cause":" "}]}'),
        fence('{"root_causes":[],"error":"internal"}'),
    ],
)
def test_failed_first_report_is_not_published_or_reviewed(offline_lab, arm, tail):
    lab = offline_lab
    example = fence(json.dumps(M6)) if arm == "m6" else EXAMPLE
    lab.replies.append(({"result": example + "\n" + tail, "total_tokens": 12}, 0))
    assert lab.invoke(arm) == 1
    assert lab.injected == lab.resets == ["one"]
    assert len(lab.calls) == 1 and not lab.reviewers
    row = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    assert row["error"] == "invalid_report" and row["root_causes"] is None
    assert row["total_tokens"] == 12 and row["usage_incomplete"]
    for path in lab.anchor.glob("one-*.json"):
        artifact = json.loads(path.read_bytes())
        assert artifact["error"] == "invalid_report" and "result" not in artifact


@pytest.mark.parametrize("arm", ["re", "m5"])
def test_later_bad_diagnosis_cannot_reuse_earlier_draft_or_first_stage(offline_lab, monkeypatch, arm):
    lab = offline_lab
    lab.replies.extend([(FIRST, 0), ({"result": EXAMPLE + "\n" + fence("{}"), "total_tokens": 11}, 0)])
    replies = iter([("question", 4), ('{"verdict":"reinvestigate"}', 5)])
    monkeypatch.setattr(anchor, "ask_reviewer", lambda *a: next(replies))
    assert lab.invoke(arm) == 1 and len(lab.calls) == 2 and lab.resets == ["one"]
    row = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    assert row["error"] == "invalid_report" and row["total_tokens"] == (30 if arm == "m5" else 21)
    assert "result" not in json.loads((lab.anchor / f"one-{arm}-r1.json").read_bytes())
    assert "result" not in json.loads((lab.anchor / f"one-{arm}-r1-a2.json").read_bytes())
    assert json.loads((lab.anchor / f"one-{arm}-r1-a1.json").read_bytes())["result"] == FIRST["result"]


@pytest.mark.parametrize(
    "arm, report, expected",
    [
        ("base", FIRST["result"], INITIAL["root_causes"]),
        ("m2", EXAMPLE + "\n" + fence('{"root_causes":[]}'), []),
        ("m6", fence(json.dumps(M6)), [ENTITY]),
    ],
)
def test_valid_arm_specific_report_is_preserved(offline_lab, arm, report, expected):
    lab = offline_lab
    lab.replies.append(({"result": report}, 0))
    assert lab.invoke(arm, ids="one") == 0
    assert json.loads((lab.anchor / "runs.jsonl").read_bytes())["root_causes"] == expected
    assert json.loads((lab.anchor / f"one-{arm}-r1.json").read_bytes())["result"] == report


@pytest.mark.parametrize(
    "first, senior, expected",
    [
        (None, None, 1),
        ("   ", None, 1),
        ("check", None, 2),
        ("check", '{"verdict":"reinvestigate","checks":"not a list"}', 2),
        ("check", '{"verdict":"reinvestigate","error":true}', 2),
        ("check", fence('{"verdict":"reinvestigate"}') + "\n" + fence("{}"), 2),
    ],
)
def test_bad_review_blocks_the_next_paid_stage(offline_lab, monkeypatch, first, senior, expected):
    lab = offline_lab
    lab.replies.append((FIRST, 0))
    reviewers = []

    def fake_review(*args):
        reviewers.append(1)
        return (first if len(reviewers) == 1 else senior), 3

    monkeypatch.setattr(anchor, "ask_reviewer", fake_review)
    assert lab.invoke("m5") == 1
    assert len(reviewers) == expected and len(lab.calls) == 1 and lab.resets == ["one"]
    row = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    assert row["total_tokens"] == 10 + 3 * expected
    assert row["stages"][-1]["verdict"] == "error"


@pytest.mark.parametrize("text, refusal", [("", None), ("  ", None), ("declined", "refusal")])
def test_stop_or_explicit_refusal_is_not_a_truncation_retry(monkeypatch, text, refusal):
    calls = []

    def create(**kw):
        calls.append(1)
        message = SimpleNamespace(content=text, refusal=refusal)
        choice = SimpleNamespace(message=message, finish_reason="stop")
        return SimpleNamespace(choices=[choice], usage=SimpleNamespace(total_tokens=7))

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=lambda **kw: client))
    monkeypatch.setattr(anchor, "cfg", lambda key, default=None: default or "synthetic")
    with pytest.raises(anchor.ReviewFailure) as exc:
        anchor.ask_reviewer("system", "message", "fake")
    assert exc.value.tokens == 7 and calls == [1]


@pytest.mark.parametrize("arm", ["base", "m5", "re"])
def test_matching_legacy_checksum_cannot_authorize_another_scenario(offline_lab, monkeypatch, arm):
    lab = offline_lab
    lab.replies.extend([(FIRST, 0), (FIRST, 0)])
    reviews = iter([("question", 4), ('{"verdict":"accept"}', 5)])
    monkeypatch.setattr(anchor, "ask_reviewer", lambda *a: next(reviews))
    assert lab.invoke(arm, ids="one") == 0
    assert lab.invoke(arm, ids="one") == 0
    answer = lab.anchor / f"one-{arm}-r1.json"
    data = json.loads(answer.read_bytes())
    if arm == "m5":
        data["review"]["senior"] = fence('{"verdict":"accept"}') + "\n" + fence("{")
    else:
        data["first_result" if arm == "re" else "result"] = EXAMPLE + "\n" + fence("{")
    answer.write_text(json.dumps(data))
    path = lab.anchor / "runs.jsonl"
    row = json.loads(path.read_bytes())
    row["answer_sha256"] = sha256(answer.read_bytes()).hexdigest()
    path.write_text(json.dumps(row) + "\n")
    with pytest.raises(SystemExit, match="incompatible"):
        lab.invoke(arm)
    assert lab.injected == lab.resets == ["one"]
