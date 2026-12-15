"""Offline batch → pilot contract. Run as a script for an additional real Holmes catalog check."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
BASE = "holmes/skills/svc-sop-v0-metrics"
GUARD = "holmes/skills/log-query-guard-v1"
NAME = "fetch-pod-logs-guard-v1"
RPC = "holmes/skills/rpc-scope-v1"
RPC_NAME = "boutique-rpc-scope-v1"


def _guard(folder=GUARD, name=NAME):
    path, = (REPO / folder).glob("*/SKILL.md")
    start, header, body = path.read_text(encoding="utf-8").split("---", 2)
    assert start == "" and path.parent.name == name
    return yaml.safe_load(header), body.strip()


def test_unfiltered_arguments_and_discovery_hint():
    header, body = _guard()
    assert header["name"] == NAME
    # Only the description is visible before fetch_skill.
    for text in ("fetch_pod_logs", "filter", "exclude_filter", "JSON null", '"null"', "有意"):
        assert text in header["description"]
    example, = re.findall(r"```json\n(.*?)\n```", body, re.S)
    assert json.loads(example) == {
        "namespace": "example", "pod_name": "example-pod", "start_time": "-300",
        "end_time": None, "filter": None, "exclude_filter": None, "limit": 40,
    }
    for text in ("保留对应", "同轮", "下一轮", "相对时间窗", "no_data"):
        assert text in body


def _ask(tmp, skills):
    """Drive both real argument parsers, stopping at the Holmes process boundary."""
    from scripts import holmes_batch as batch, holmes_pilot as pilot

    class ReachedAsk(Exception):
        pass

    def ignore(*args):
        pass

    def offline_run(cmd, **kwargs):
        if cmd[0] == sys.executable:
            assert Path(cmd[1]).name == "holmes_pilot.py"
            patch.setattr(sys, "argv", cmd[1:])
            pilot.main()
            pytest.fail("pilot returned before holmes ask")
        assert cmd[:2] == ["offline-holmes", "ask"]
        # Only the per-process staging directory varies between identical runs.
        i = cmd.index("--json-output-file") + 1
        staged = Path(cmd[i])
        assert staged.parent.parent == tmp and staged.parent.name.startswith(".holmes-")
        assert staged.name == "result.json" and not staged.exists()
        raise ReachedAsk([*cmd[:i], staged.name, *cmd[i + 1:]], kwargs["env"])

    with pytest.MonkeyPatch.context() as patch:
        marker = tmp / "empty"
        marker.touch()
        patch.setattr(os, "environ", {
            "ADMIN_CONTEXT": "offline", "LAB_K8S_DIR": str(tmp), "LLM_API_KEY": "unused",
            "METRICS_TOKEN_FILE": str(marker),
        })
        patch.setattr(subprocess, "run", offline_run)
        patch.setattr(batch, "REPO", tmp)
        patch.setattr(pilot, "OUT", tmp)
        patch.setattr(pilot, "HOLMES", "offline-holmes")
        patch.setattr(pilot, "load_dotenv", ignore)
        scenario = {"id": "example", "app": "boutique", "bank": 4, "pool": "learn", "symptom": "example"}
        patch.setattr(pilot, "load_scenarios", lambda **kwargs: [scenario])
        patch.setattr(pilot, "KubectlRunner", lambda **kwargs: object())
        patch.setattr(pilot, "make_lifecycle", lambda *args: SimpleNamespace(
            ns="example", confirm_since="", verify_healthy=ignore, inject=ignore, confirm=ignore, reset=ignore,
        ))
        patch.setattr(pilot.remediate, "observe", lambda *args, **kwargs: {"requests": 0, "seconds": 45})
        with pytest.raises(ReachedAsk) as captured:
            batch.run_one("example", tmp / "result.json", 25, [], skills=skills, metrics=True)
        return captured.value.args


def test_opt_in_changes_only_custom_skill_paths(tmp_path):
    _, default = _ask(tmp_path, "")
    assert "CUSTOM_SKILL_PATHS" not in default
    cmd, baseline = _ask(tmp_path, BASE)
    treatment_cmd, treatment = _ask(tmp_path, f"{BASE},{GUARD}")
    assert baseline["CUSTOM_SKILL_PATHS"] == str(REPO / BASE)
    assert treatment_cmd == cmd
    assert treatment == {**baseline, "CUSTOM_SKILL_PATHS": f"{REPO / BASE},{REPO / GUARD}"}
    assert "time_skills" in treatment["ENABLED_PROMPTS"].split(",")
    assert "--system-prompt-additions" in cmd and "--custom-toolsets" in cmd
    config = yaml.safe_load(Path(cmd[cmd.index("--config") + 1]).read_text(encoding="utf-8"))
    assert not config.get("custom_skill_paths")
    for name in ("skills", "kubernetes/logs"):
        assert config["toolsets"][name]["enabled"] is True


def test_rpc_scope_is_an_independent_opt_in(tmp_path):
    header, body = _guard(RPC, RPC_NAME)
    assert header["name"] == RPC_NAME
    assert "未知" in header["description"] and "GetProduct" not in header["description"]
    for key in ("ListProducts", "GetProduct", "最多保留四件", "遇错停止", "GetQuote", "Convert",
                "不要重发订单", "尚未覆盖的区间", "同一请求"):
        assert key in body
    assert not re.search(r"\b(?:FL|FT|FV|BH)\d+", body + header["description"])
    baseline, old = _ask(tmp_path, BASE)
    actual, enabled = _ask(tmp_path, f"{BASE},{RPC}")
    assert actual == baseline
    assert enabled == {**old, "CUSTOM_SKILL_PATHS": f"{REPO / BASE},{REPO / RPC}"}


def verify_holmes_catalog():
    """Optional integration check with the runner's actual loader and user-prompt template."""
    from holmes.plugins.skills import skill_loader
    from holmes.utils.global_instructions import generate_skills_args
    from jinja2 import Template

    template = Path(skill_loader.__file__).resolve().parents[1] / "prompts" / "base_user_prompt.jinja2"
    with TemporaryDirectory() as tmp:
        for extra, name in (("", NAME), (GUARD, NAME), (RPC, RPC_NAME)):
            enabled = bool(extra)
            header, body = _guard(extra or GUARD, name)
            skills = f"{BASE},{extra}" if enabled else BASE
            cmd, env = _ask(Path(tmp), skills)
            paths = env["CUSTOM_SKILL_PATHS"].split(",")
            catalog = skill_loader.load_skill_catalog(custom_skill_paths=paths)
            args = generate_skills_args(catalog)
            prompt = Template(template.read_text(encoding="utf-8")).render(
                user_prompt=cmd[2], skills_enabled="time_skills" in env["ENABLED_PROMPTS"].split(","), **args,
            )
            assert (name in prompt) is enabled
            assert (header["description"] in prompt) is enabled
            assert body not in prompt
            disk = skill_loader.load_filesystem_skills(paths)
            assert not disk.problems
            assert [s.content for s in disk.skills if s.name == name] == ([body] if enabled else [])
            print(f"{len(disk.skills)} skills, {name} enabled={enabled}")


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    verify_holmes_catalog()
