"""No live model, incident records, cluster or persisted library."""

import json
import sys
from types import SimpleNamespace as NS

import pytest

from boutique import reflect as rf

DOC = "---\nname: boutique-test\ndescription: d\n---\n\n# 排查手册\n\n保留正文\n"
SOP = "boutique-test/SKILL.md"
ADD = {"op": "add", "sop": "boutique-test", "text": "核对实际耗时"}
REPLY = json.dumps({"changes": [ADD]})
OBS = {
    "seconds": 75,
    "requests": 200,
    "slow_180ms": 150,
    "share_slow": 0.75,
    "p50_ms": 410,
    "p90_ms": 2000,
    "p99_ms": 2100,
    "http_500": 0,
    "checkout_attempts": 5,
    "checkout_failed": 0,
    "resolved": False,
}


def incident(sid):
    return {
        "scenario": sid,
        "before": OBS,
        "outcome": "agent_stopped",
        "rounds": [{"round": 1, "answer": f"首轮分析 {sid}", "plan": {"actions": []}}],
    }


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(rf, "REPO", tmp_path)
    monkeypatch.setitem(sys.modules, "openai", None)
    for sub in ("base/boutique-test", "scenarios", "runs"):
        (tmp_path / sub).mkdir(parents=True)
    (tmp_path / "base" / SOP).write_text(DOC, encoding="utf-8")
    rows = []
    for sid in ("demo", "second", "private"):
        rows.append(
            {
                "id": sid,
                "pool": "learn" if sid != "private" else "held",
                "symptom": "页面变慢",
                "answer": {"explanation": "SYNTHETIC_KEY"},
            }
        )
        (tmp_path / "runs" / f"{sid}.json").write_text(json.dumps(incident(sid)), encoding="utf-8")
    (tmp_path / "scenarios" / "boutique_hard.yaml").write_text(
        json.dumps({"scenarios": rows}), encoding="utf-8"
    )

    def run(*flags, mode="B", ids="demo", external=True, out="out"):
        argv = [
            "reflect.py",
            "--out",
            out,
            "--base",
            "base",
            "--mode",
            mode,
            "--ids",
            ids,
            "--runs",
            "runs",
            *flags,
        ]
        if external:
            argv.extend(["--external", "exchange"])
        monkeypatch.setattr(sys, "argv", argv)
        return rf.main()

    return NS(
        root=tmp_path,
        run=run,
        prompt=tmp_path / "exchange/demo.prompt.md",
        reply=tmp_path / "exchange/demo.response.json",
        output=tmp_path / "out" / SOP,
        log=tmp_path / "out.log.json",
    )


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


@pytest.mark.parametrize("external", [True, False])
def test_preview_no_sdk_no_write_no_key(lab, external, capsys):
    before = tree(lab.root)
    lab.run("--dry", external=external)
    assert before == tree(lab.root)
    text = capsys.readouterr().out
    assert "首轮分析 demo" in text and "SYNTHETIC_KEY" not in text


@pytest.mark.parametrize("ids", ["", "demo,demo", "demo,unknown", "../demo", "private", "demo,private"])
def test_validate_whole_learning_list_before_first_prompt(lab, ids):
    with pytest.raises(SystemExit):
        lab.run(ids=ids)
    assert not lab.prompt.exists() and not lab.output.exists()


def test_handshake_skips_committed_incident_and_uses_new_library(lab):
    lab.run(ids="demo,second")
    assert "SYNTHETIC_KEY" not in lab.prompt.read_text(encoding="utf-8")
    assert not lab.output.exists() and not lab.log.exists()
    lab.reply.write_text(REPLY, encoding="utf-8")
    lab.run(ids="demo,second")
    body = lab.output.read_text(encoding="utf-8")
    assert "保留正文" in body and rf.items_of(body) == [("E1", "demo", ADD["text"])]
    prompt = (lab.prompt.parent / "second.prompt.md").read_text(encoding="utf-8")
    assert ADD["text"] in prompt and "首轮分析 second" in prompt and "SYNTHETIC_KEY" not in prompt
    before = tree(lab.root)
    lab.run(ids="demo,second")
    assert tree(lab.root) == before
    assert len(json.loads(lab.log.read_bytes())) == 1


@pytest.mark.parametrize("drift", ["method", "mode", "record", "library"])
def test_stale_response_never_applied(lab, drift):
    lab.run()
    lab.reply.write_text(REPLY, encoding="utf-8")
    if drift == "record":
        data = incident("demo")
        data["rounds"][0]["answer"] = "更新记录"
        (lab.root / "runs/demo.json").write_text(json.dumps(data), encoding="utf-8")
    if drift == "library":
        (lab.root / "base" / SOP).write_text(
            DOC.replace("description: d", "description: new"), encoding="utf-8"
        )
    before = tree(lab.root)
    with pytest.raises(SystemExit, match="prompt differs"):
        lab.run(*(["--method"] if drift == "method" else []), mode="C" if drift == "mode" else "B")
    assert before == tree(lab.root)


@pytest.mark.parametrize("payload", [REPLY + "discard", '{"changes":[],"changes":[]}', '["x"]', "oops"])
def test_partial_or_ambiguous_external_response_changes_nothing(lab, payload):
    lab.run()
    lab.reply.write_text(payload, encoding="utf-8")
    before = tree(lab.root)
    with pytest.raises(SystemExit):
        lab.run()
    assert before == tree(lab.root)


@pytest.mark.parametrize("bad", ["scenario", "no_rounds", "plan", "exit", "error", "plan_error", "duplicate"])
def test_invalid_diagnosis_never_requests_reflection(lab, bad):
    data = incident("demo")
    if bad == "scenario":
        data["scenario"] = "second"
    elif bad == "no_rounds":
        data["rounds"] = []
    else:
        data["rounds"][0][bad] = 1
    payload = json.dumps(data) if bad != "duplicate" else '{"rounds":[],' + json.dumps(data)[1:]
    (lab.root / "runs/demo.json").write_text(payload, encoding="utf-8")
    with pytest.raises(SystemExit):
        lab.run()
    assert not lab.prompt.exists() and not lab.output.exists()


@pytest.mark.parametrize(
    "patch",
    [
        {"sop": []},
        {"text": None},
        {"text": 5},
        {"text": True},
        {"text": {"op": "add"}},
        {"text": "正文\n" + rf.END},
        {"text": rf.SECTION},
        {"text": "\0"},
    ],
)
def test_unusable_model_fields_do_not_enter_sop(patch):
    lib = {ADD["sop"]: []}
    assert not rf.apply(lib, [{**ADD, **patch}], "demo")[0]["applied"]
    assert not lib[ADD["sop"]]


def test_source_is_an_id_not_a_substring():
    lib = {ADD["sop"]: [("E1", "demo2", "test")]}
    rf.apply(lib, [{**ADD, "op": "modify", "id": "E1"}], "demo")
    assert lib[ADD["sop"]][0][1] == "demo2、demo"


def fake_model(monkeypatch, *, finish="stop", content=REPLY, **fields):
    calls = []

    def request(**kwargs):
        calls.append(kwargs)
        msg = NS(**{"role": "assistant", "content": content, **fields})
        return NS(choices=[NS(finish_reason=finish, message=msg)], usage=NS(total_tokens=321))

    def client(**settings):
        assert settings["max_retries"] == 0
        return NS(chat=NS(completions=NS(create=request)))

    monkeypatch.setitem(sys.modules, "openai", NS(OpenAI=client))
    monkeypatch.setitem(sys.modules, "make_experience", NS(dotenv=lambda: {"LLM_API_KEY": "dummy"}))
    return calls


@pytest.mark.parametrize(
    "fields",
    [
        {"finish": "length"},
        {"finish": None},
        {"refusal": "stop"},
        {"tool_calls": [{}]},
        {"function_call": {}},
        {"role": "user"},
        {"content": []},
        {"content": "prefix" + REPLY},
    ],
)
def test_incomplete_api_result_never_writes_to_library(lab, monkeypatch, fields):
    calls = fake_model(monkeypatch, **fields)
    with pytest.raises(SystemExit):
        lab.run(external=False)
    assert len(calls) == 1 and not lab.output.exists() and not lab.log.exists()


def test_exact_same_two_messages_for_external_and_direct(lab, monkeypatch):
    lab.run()
    calls = fake_model(monkeypatch)
    lab.run(external=False)
    m = calls[0]["messages"]
    assert lab.prompt.read_text(encoding="utf-8") == m[0]["content"] + "\n\n" + m[1]["content"] + "\n"
    assert json.loads(lab.log.read_bytes())[0]["tokens"] == 321
    assert ADD["text"] in lab.output.read_text(encoding="utf-8")


def test_healthy_first_window_skips_sdk_and_sops(lab, capsys):
    data = incident("demo")
    data.update(rounds=[], outcome="resolved_without_verified_fix", recovery_stage="initial_observation")
    data["before"] = dict(OBS, resolved=True, slow_180ms=0, share_slow=0, p50_ms=10, p90_ms=10, p99_ms=10)
    (lab.root / "runs/demo.json").write_text(json.dumps(data), encoding="utf-8")
    lab.run(external=False)
    assert "already recovered" in capsys.readouterr().out
    assert not lab.log.exists() and not lab.output.exists()


def test_dry_never_replays(lab):
    before = tree(lab.root)
    with pytest.raises(SystemExit):
        lab.run("--dry", "--replay")
    assert before == tree(lab.root)


def test_cannot_modify_an_unseen_or_replaced_entry_in_one_reply():
    lib = {ADD["sop"]: [("E1", "old", "prior")]}
    modify = {**ADD, "op": "modify", "id": "E1", "text": "never seen this"}
    remove = {"sop": ADD["sop"], "op": "remove", "id": "E1"}
    result = rf.apply(lib, [remove, ADD, modify], "second")
    assert [item["applied"] for item in result] == [True, True, False]
    assert lib[ADD["sop"]] == [("E1", "second", ADD["text"])]
