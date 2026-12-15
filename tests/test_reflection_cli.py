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


def accept(lab, out="out"):
    lab.run(out=out)
    lab.reply.write_text(REPLY, encoding="utf-8")
    lab.run(out=out)


def test_replay_keeps_prior_tree_and_log_check_is_read_only(lab, capsys):
    accept(lab)
    before = tree(lab.root)
    lab.run("--check")
    assert "verified 1 incidents" in capsys.readouterr().out
    assert tree(lab.root) == before
    lab.output.write_text("unrelated manual edit", encoding="utf-8")
    with pytest.raises(SystemExit):
        lab.run("--check")
    with pytest.raises(SystemExit):
        lab.run(ids="demo,second")
    assert not (lab.prompt.parent / "second.prompt.md").exists()
    lab.run("--replay")
    (archive,) = lab.root.glob("previous-out-*")
    assert (archive / SOP).read_text(encoding="utf-8") == "unrelated manual edit"
    assert lab.output.read_bytes() == before[str(lab.output.relative_to(lab.root))]
    assert lab.log.read_bytes() == before["out.log.json"]
    lab.run("--check")


def test_missing_output_never_triggers_an_extra_call_or_a_blank_library(lab, monkeypatch):
    calls = fake_model(monkeypatch)
    lab.run(external=False)
    lab.output.parents[1].rename(lab.root / "preserve")
    with pytest.raises(SystemExit, match="replay"):
        lab.run(ids="demo,second", external=False)
    assert len(calls) == 1 and not lab.output.exists()
    lab.run("--replay")
    assert lab.output.read_bytes() == (lab.root / "preserve" / SOP).read_bytes()


def test_interruption_between_journal_and_sop_is_recoverable_without_another_charge(lab, monkeypatch):
    calls = fake_model(monkeypatch)
    lab.run(external=False)
    before = lab.output.read_bytes()
    original = rf.holmes_io.write_atomic

    def fail(path, text):
        if path.name == "SKILL.md":
            raise OSError("simulated write failure")
        original(path, text)

    with monkeypatch.context() as patch:
        patch.setattr(rf.holmes_io, "write_atomic", fail)
        with pytest.raises(SystemExit):
            lab.run(ids="demo,second", external=False)
    assert len(calls) == 2 and lab.output.read_bytes() == before
    assert len(json.loads(lab.log.read_bytes())) == 2
    with pytest.raises(SystemExit, match="replay"):
        lab.run(ids="demo,second", external=False)
    lab.run("--replay")
    lab.run(ids="demo,second", external=False)
    assert len(calls) == 2 and len(rf.items_of(lab.output.read_text(encoding="utf-8"))) == 2


def test_dotted_library_names_never_share_journals(lab):
    accept(lab, "lib.B")
    accept(lab, "lib.C")
    assert (lab.root / "lib.B.log.json").exists() and (lab.root / "lib.C.log.json").exists()
    assert not (lab.root / "lib.log.json").exists()
    (lab.root / "lib.B.log.json").rename(lab.root / "lib.log.json")
    with pytest.raises(SystemExit, match="ambiguous legacy"):
        lab.run("--replay", out="lib.B")
    assert (lab.root / "lib.B" / SOP).exists()


@pytest.mark.parametrize(
    "value",
    [
        "bad",
        "null",
        "{}",
        '[{"scenario":"a","scenario":"a","changes":[]}]',
        '[{"scenario":"a","changes":[]},{"scenario":"a","changes":[]}]',
        '[{"scenario":"a","changes":[{}]}]',
        '[{"scenario":"a","changes":[],"score":1e999}]',
    ],
)
def test_malformed_history_cannot_move_output(lab, value):
    accept(lab)
    lab.log.write_text(value, encoding="utf-8")
    prior = tree(lab.root)
    with pytest.raises(SystemExit):
        lab.run("--replay")
    assert tree(lab.root) == prior


@pytest.mark.parametrize(
    "field", ["prior_sha256", "sop_sha256", "prompt_sha256", "applied", "text", "id", "count", "base"]
)
def test_inconsistent_replay_never_replaces_the_output(lab, field):
    accept(lab)
    data = json.loads(lab.log.read_bytes())
    row = data[0]
    if field == "base":
        (lab.root / "base" / SOP).write_text(DOC + "changed", encoding="utf-8")
    elif field == "applied":
        row["changes"][0]["applied"] = False
    elif field == "text":
        row["changes"][0]["change"]["text"] = "different"
    elif field == "id":
        row["changes"][0]["id"] = "E2"
    elif field == "count":
        row["entries_total"] = True
    else:
        row[field] = "incorrect"
    lab.log.write_text(json.dumps(data), encoding="utf-8")
    prior = tree(lab.root)
    with pytest.raises(SystemExit):
        lab.run("--replay")
    assert tree(lab.root) == prior


@pytest.mark.parametrize(
    "options", [{"mode": "C"}, {"external": False}, {"flag": "--scope"}, {"flag": "--method"}]
)
def test_cannot_mix_modes_and_rules_on_resume(lab, options):
    accept(lab)
    flags = [options["flag"]] if "flag" in options else []
    with pytest.raises(SystemExit, match="differ from the log"):
        lab.run(
            *flags, ids="demo,second", mode=options.get("mode", "B"), external=options.get("external", True)
        )


def test_both_writers_respect_lock_preview_remains_available(lab):
    accept(lab)
    before = tree(lab.root)
    with rf.reflection_store.exclusive(lab.root / "base", lab.root / "out"):
        for flags in ([], ["--replay"]):
            with pytest.raises(SystemExit, match="lock"):
                lab.run(*flags, ids="demo,second")
        lab.run("--dry", ids="demo,second")
    assert before == tree(lab.root)


def test_replay_empty_library_and_legacy_before_text(lab):
    lab.log.write_text('[{"scenario":"demo","changes":[]}]', encoding="utf-8")
    lab.run("--replay")
    assert lab.output.read_text(encoding="utf-8") == DOC
    log = [
        {"scenario": "BH01", "changes": [{"change": ADD, "applied": True, "id": "E1"}]},
        {
            "scenario": "CL10",
            "changes": [
                {
                    "change": {**ADD, "op": "modify", "id": "E1", "text": "改写"},
                    "applied": True,
                    "before": "旧截断格式",
                }
            ],
        },
    ]
    lab.log.write_text(json.dumps(log), encoding="utf-8")
    lab.run("--replay")
    assert rf.items_of(lab.output.read_text(encoding="utf-8")) == [("E1", "BH01、CL10", "改写")]
    lab.run("--check")


def test_truncation_at_space_survives_commit_and_replay(lab):
    lab.run()
    prefix = "字" * (rf.MAX_TEXT - 1)
    lab.reply.write_text(json.dumps({"changes": [{**ADD, "text": prefix + " next"}]}), encoding="utf-8")
    lab.run()
    lab.run("--check")
    lab.run("--replay")
    assert rf.items_of(lab.output.read_text(encoding="utf-8")) == [("E1", "demo", prefix)]


def test_entry_number_limit_cannot_poison_journal(lab):
    base = lab.root / "base" / SOP
    original = [("E99999999", "demo0", "previous")]
    base.write_text(
        DOC.replace("# 排查手册\n\n保留正文", rf.with_items("# 排查手册\n\n保留正文", original)),
        encoding="utf-8",
    )
    accept(lab)
    assert json.loads(lab.log.read_bytes())[0]["changes"][0]["applied"] is False
    lab.run("--check")
    assert rf.items_of(lab.output.read_text(encoding="utf-8")) == original


def test_cannot_relabel_external_response_for_second_model(lab):
    lab.run("--writer", "A")
    lab.reply.write_text(REPLY, encoding="utf-8")
    lab.run("--writer", "A")
    with pytest.raises(SystemExit, match="writer"):
        lab.run("--writer", "B", out="secondLibrary")
    assert not (lab.root / "secondLibrary.log.json").exists()
    assert json.loads(lab.log.read_bytes())[0]["writer"] == "A"
    assert "writer" not in lab.prompt.read_text(encoding="utf-8")


@pytest.mark.parametrize("key", ["LLM_BASE_URL", "LLM_MODEL"])
def test_changed_direct_model_or_endpoint_stops_before_dispatch(lab, monkeypatch, key):
    calls = fake_model(monkeypatch)
    settings = {
        "LLM_API_KEY": "dummy-private-secret",
        "LLM_BASE_URL": "https://synthetic.invalid/custom",
        "LLM_MODEL": "A",
    }
    monkeypatch.setattr(sys.modules["make_experience"], "dotenv", lambda: settings)
    lab.run(external=False)
    saved = lab.log.read_text(encoding="utf-8")
    assert "dummy-private-secret" not in saved and "synthetic.invalid" not in saved
    settings[key] += "B"
    with pytest.raises(SystemExit, match="model or endpoint"):
        lab.run(ids="demo,second", external=False)
    assert len(calls) == 1 and lab.log.read_text(encoding="utf-8") == saved


@pytest.mark.parametrize("how", ["changed", "moved", "edited_hash"])
def test_resume_checks_prior_material_even_if_only_new_ids_are_requested(lab, monkeypatch, how):
    calls = fake_model(monkeypatch)
    lab.run(external=False)
    extra = []
    if how == "changed":
        data = incident("demo")
        data["rounds"][0]["answer"] = "changed material"
        (lab.root / "runs/demo.json").write_text(json.dumps(data), encoding="utf-8")
    if how == "moved":
        (lab.root / "runs").rename(lab.root / "other")
        extra = ["--runs", "other"]
    if how == "edited_hash":
        data = json.loads(lab.log.read_bytes())
        data[0]["prompt_sha256"] = "0" * 64
        lab.log.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit, match="differs from the log"):
        lab.run(*extra, ids="second", external=False)
    assert len(calls) == 1


def test_ignored_second_round_cannot_change_the_blind_arm(lab):
    accept(lab)
    data = incident("demo")
    data["rounds"].append({"answer": "LATER_SECRET", "error": True})
    (lab.root / "runs/demo.json").write_text(json.dumps(data), encoding="utf-8")
    lab.run(ids="second")
    assert "LATER_SECRET" not in (lab.prompt.parent / "second.prompt.md").read_text(encoding="utf-8")
