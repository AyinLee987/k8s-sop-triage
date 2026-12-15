"""Start HolmesGPT's HTTP server (POST /api/chat) as the alert-triggered triage agent (docs/ALERTING.md section 8).

Runs inside the k8s-sop-holmes-server container (docker/holmes-server.Dockerfile), started by
scripts/Start-AlertTriage.ps1. The agent is the one of the fourth bank's baseline (tag v4-learn-S0):

  same HolmesGPT commit and toolsets (holmes/config.yaml), the container metrics tool (holmes/toolsets-metrics.yaml),
  the basic SOP (holmes/skills/svc-sop-v0-metrics), 25 steps, the model from .env (LLM_MODEL), HolmesGPT's own
  general_instructions and style_guide replaced by holmes/prompts/system-v3.md (ENABLED_PROMPTS here; the text itself
  comes with every request as additional_system_prompt, see scripts/alert_receiver.py), and the read-only account.

The API key is read from .env inside the container and handed to HolmesGPT through the environment only.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from triage.runner import cfg, load_dotenv  # noqa: E402

SERVER = "/opt/holmes-server/server.py"
CONFIG_DIR = Path("/tmp/holmes-config")


def server_config(model: str, max_steps: int, metrics: bool) -> dict:
    """holmes/config.yaml (the experiment's toolsets) plus what `holmes ask` got on its command line."""
    conf = yaml.safe_load((REPO / "holmes" / "config.yaml").read_text(encoding="utf-8"))
    conf["model"] = f"openai/{model}"
    conf["max_steps"] = max_steps
    if metrics:
        conf["custom_toolsets"] = [str(REPO / "holmes" / "toolsets-metrics.yaml")]
    return conf


def server_env(base: dict, kubeconfig: str, metrics_token: str | None, skills: list[str], port: int) -> dict:
    """The environment `holmes ask` got in scripts/holmes_pilot.py, for the server."""
    from holmes_pilot import ENABLED_PROMPTS_V3

    env = {k: v for k, v in base.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
    env.update({
        "KUBECONFIG": kubeconfig,
        "OPENAI_API_KEY": cfg("LLM_API_KEY"),
        "OPENAI_API_BASE": cfg("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/v1",
        "HTTPS_PROXY": base.get("HTTPS_PROXY", ""),
        "NO_PROXY": base.get("NO_PROXY", base.get("no_proxy", "")) + ",127.0.0.1,localhost",
        "TOOL_MEMORY_LIMIT_MB": "1536",
        "ENABLED_PROMPTS": ENABLED_PROMPTS_V3,
        "HOLMES_CONFIGPATH_DIR": str(CONFIG_DIR),
        "HOLMES_HOST": "0.0.0.0",
        "HOLMES_PORT": str(port),
        "TRACE_TOKEN_USAGE": "true",      # one log line per request with the token counts
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
    })
    if skills:
        env["CUSTOM_SKILL_PATHS"] = ",".join(skills)
    else:
        env.pop("CUSTOM_SKILL_PATHS", None)
    if metrics_token:
        env["METRICS_TOKEN_FILE"] = metrics_token
    else:
        env.pop("METRICS_TOKEN_FILE", None)
    return env


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kubeconfig", default="/creds/diag.kubeconfig", help="the read-only account (scripts/make_diag_kubeconfig.py)")
    ap.add_argument("--metrics-token", default="/creds/metrics.token", help="token that may only read node metrics; empty = no metrics tool")
    ap.add_argument("--skills", default="holmes/skills/svc-sop-v0-metrics", help="comma-separated skill directories relative to the repo")
    ap.add_argument("--model", default=None, help="default: LLM_MODEL from .env")
    ap.add_argument("--max-steps", type=int, default=25)
    ap.add_argument("--port", type=int, default=5050)
    args = ap.parse_args()
    load_dotenv()

    for path in [args.kubeconfig] + ([args.metrics_token] if args.metrics_token else []):
        if not Path(path).is_file():
            sys.exit(f"missing {path} (scripts/Start-AlertTriage.ps1 mints it)")
    skills = [str(REPO / d) for d in args.skills.split(",") if d]
    missing = [d for d in skills if not Path(d).is_dir()]
    if missing:
        sys.exit(f"skill directories not found: {missing}")
    model = args.model or cfg("LLM_MODEL", "deepseek-flash")
    metrics = bool(args.metrics_token)

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    (CONFIG_DIR / "config.yaml").write_text(yaml.safe_dump(server_config(model, args.max_steps, metrics), sort_keys=False),
                                            encoding="utf-8")
    env = server_env(dict(os.environ), args.kubeconfig, args.metrics_token or None, skills, args.port)
    print(f"HolmesGPT server: model openai/{model}, {args.max_steps} steps, skills {args.skills or '-'}, "
          f"metrics tool {'on' if metrics else 'off'}, port {args.port}", flush=True)
    os.execve(sys.executable, [sys.executable, SERVER], env)


if __name__ == "__main__":
    sys.exit(main())
