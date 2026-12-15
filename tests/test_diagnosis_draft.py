"""Punctuation can be checked offline, but a draft cannot become an actionable answer."""

from __future__ import annotations

import json
from hashlib import sha256

import pytest

from scripts.trajectory_review import prepare
from triage import diagnosis_draft as draft
from triage.trajectory import parse_report, review

FENCE = chr(96) * 3
PHRASE = "外文引号"
LITERAL = '这里的"外文引号"必须转义'
SUFFIX = "\n".join(draft._CLOSERS)


def example():
    return {
        "root_causes": [
            {
                "object": "frontend",
                "role": "primary",
                "mechanism": "unknown",
                "confidence": "medium",
                "cause": "cause",
                "evidence": ["evidence"],
                "alternatives": [],
                "explains": "delays",
            }
        ],
        "not_causes": [{"object": "cartservice", "why": LITERAL}],
        "unexplained": ['另一处"应用 / network 3.0"同样如此'],
        "explanation": "段落保留",
    }


def answer(body):
    return "前文 🧪\r\n" + FENCE + "JSON\r\n" + body + "\r\n" + FENCE


def broken(data=None):
    data = example() if data is None else data
    return json.dumps(data, ensure_ascii=False, indent=1).replace('\\"', '"')


def early():
    text = json.dumps(example(), ensure_ascii=False)
    return text[:-1].replace(', "explanation"', '}\n "explanation"')


def apply(text, diff):
    original = text
    assert sha256(text.encode()).hexdigest() == diff["answer_sha256"]
    assert sorted(x["offset"] for x in diff["changes"]) == [x["offset"] for x in diff["changes"]]
    for change in reversed(diff["changes"]):
        at = change["offset"]
        line = text.split("\n")[change["line"] - 1]
        assert at == sum(len(v) + 1 for v in text.split("\n")[: change["line"] - 1]) + change["column"] - 1
        assert line[change["column"] - 1 :].startswith(change["old"])
        text = text[:at] + change["new"] + text[at + len(change["old"]) :]
    body = text[diff["body_start"] : diff["body_end"] + len(text) - len(original)]
    assert sha256(body.encode()).hexdigest() == diff["body_sha256"]
    return json.loads(body)


@pytest.mark.parametrize(
    ("body", "kind", "markers"),
    [(broken(), "embedded_quotes", False), (early(), "early_close", False), (early(), "early_close", True)],
)
def test_reversible_positions_and_intact_values(body, kind, markers):
    text = answer(body) + ("\n" + SUFFIX if markers else "")
    diff = draft.suggest(text)
    assert diff["kind"] == kind and diff["trailing_markers"] == markers
    assert apply(text, diff) == example()
    assert diff["counts"] == {"root_causes": 1, "not_causes": 1, "unexplained": 1}
    assert "frontend" not in json.dumps(diff)
    assert ("协议标记" in draft.markdown(diff)) == markers
    assert parse_report({"result": text}) is None


@pytest.mark.parametrize(
    "bad",
    [
        answer(json.dumps(example())),
        answer(broken()) + "\n撤回",
        answer(early()) + "\n执行其他命令",
        answer(broken()) + "\n" + answer(broken()),
        answer(broken())[:-1],
        answer(broken().replace(PHRASE, "x,y")),
        answer(broken().replace(PHRASE, "x:y")),
        answer(broken().replace(PHRASE, "a\\b")),
        answer(broken().replace(PHRASE, "a" * 130)),
        answer(broken().replace(PHRASE, "测试" * 80000)),
        answer(broken().replace('外文引号"必须', "外文引号必须")),
        answer(broken().replace('"frontend"', '"frontend","object":"ignored"')),
        answer(broken().replace('"段落保留"', r'"\ud800"')),
        answer(early().replace('"explanation":', '"actions":')),
        answer(early() + ', "actions": []'),
        answer(broken(dict(example(), actions=[]))),
        answer(broken(dict(example(), error="bad"))),
        answer(broken(dict(example(), unexplained=[LITERAL] * 6))),
        answer(broken(dict(example(), root_causes=[{"object": "bad"}]))),
        answer(broken(dict(example(), not_causes=[{"object": "a", "why": None}]))),
        answer(broken(dict(example(), unexplained=[None]))),
        answer(broken(dict(example(), explanation=float("inf")))),
        broken(),
    ],
)
def test_no_free_form_json_rewrite(bad):
    assert draft.suggest(bad) is None


def trace():
    text = answer(broken())
    request = {"id": "a", "function": {"name": "fetch_skill", "arguments": "{}"}}
    return {
        "finish_reason": "stop",
        "result": text,
        "messages": [
            {"role": "assistant", "tool_calls": [request]},
            {"role": "tool", "tool_call_id": "a", "content": "ok"},
            {"role": "assistant", "content": text},
        ],
        "tool_calls": [{"tool_name": "fetch_skill", "tool_call_id": "a", "result": {"status": "success"}}],
    }


@pytest.mark.parametrize(
    "alter",
    [
        lambda r: r.update(finish_reason="length"),
        lambda r: r.update(error="api"),
        lambda r: r.pop("finish_reason"),
        lambda r: r["messages"].pop(1),
        lambda r: r["messages"][-1].update(content="withdrawn"),
    ],
)
def test_do_not_salvage_incomplete_trajectory(alter):
    raw = trace()
    alter(raw)
    assert draft.diagnostic(raw, review(raw)) is None


def test_draft_never_enters_review_packet(tmp_path):
    raw = trace()
    src, out = tmp_path / "trace.json", tmp_path / "review"
    src.write_text(json.dumps(raw))
    summary = prepare(src, out)
    assert summary["syntax_notes"] == 1 and summary["states"] == {"abstain": 1}
    (packet,) = (out / "packets").iterdir()
    task = json.loads(packet.read_bytes())
    assert task["trace"] == review(raw) and not task["trace"]["claims"]
    folder = out / "local" / packet.stem
    diff = json.loads((folder / "syntax.json").read_bytes())
    assert apply(raw["result"], diff) == example()
    assert json.loads((folder / "candidate.json").read_bytes())["suggested_answer"] is None
    assert json.loads(src.read_bytes()) == raw
    assert "段落保留" not in (out / "local" / "syntax.md").read_text("utf8")
