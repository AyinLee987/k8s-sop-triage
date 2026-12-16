"""Start a single isolated Holmes CLI with a single opt-in feedback adapter."""

from __future__ import annotations

import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.holmes_log_ms import load_logs
from triage import log_feedback, log_precision


def main():
    root = log_feedback.installed_root()
    with_ms = sys.argv[1:2] == ["--with-window-ms"]
    if with_ms:
        del sys.argv[1]
    with_endpoint = sys.argv[1:2] == ["--with-endpoint-feedback"]
    with_cart = sys.argv[1:2] == ["--with-cart-feedback"]
    with_coach = sys.argv[1:2] == ["--with-coach-feedback"]
    with_coach_v2 = sys.argv[1:2] == ["--with-coach-feedback-v2"]
    if with_endpoint or with_cart or with_coach or with_coach_v2:
        del sys.argv[1]
    if sys.argv[1:2] and sys.argv[1].startswith("--with-"):
        raise SystemExit("unexpected or repeated feedback option")
    sys.argv[0] = "holmes"
    # Preserve the upstream entry point's certificate initialization order.
    from holmes.main import run

    if with_endpoint:
        from triage import endpoint_feedback

        _configure(root, with_ms, adapter=endpoint_feedback)
    elif with_cart:
        from triage import cart_feedback

        _configure(root, with_ms, adapter=cart_feedback)
    elif with_coach or with_coach_v2:
        from triage import coach_feedback

        if with_coach_v2:
            _configure(root, with_ms, adapter=coach_feedback, coach_mode=coach_feedback.ARGUMENT_MODE)
        else:
            _configure(root, with_ms, adapter=coach_feedback)
    else:
        _configure(root, with_ms)
    return run()


def _configure(root, with_ms, *, adapter=log_feedback, coach_mode=None):
    options = {}
    if coach_mode is not None:
        from triage import coach_feedback

        if adapter is not coach_feedback or coach_mode != coach_feedback.ARGUMENT_MODE:
            raise SystemExit("unexpected coach feedback version")
        options["mode"] = coach_mode
    from holmes.core import (
        json_schema_coerce,
        models,
        safeguards,
        tool_calling_llm,
        tools,
    )

    if (
        with_ms or adapter is log_feedback or getattr(adapter, "TOOL", None) == "fetch_pod_logs"
        or getattr(adapter, "USES_POD_LOGS", False)
    ):
        logs = load_logs(root)
    for module in (json_schema_coerce, models, safeguards, tool_calling_llm, tools):
        filename = module.__name__.rsplit(".", 1)[-1] + ".py"
        if Path(module.__file__).resolve() != root / "holmes/core" / filename:
            raise SystemExit("unexpected Holmes package location")
    if with_ms:
        log_precision.install(vars(logs))
        log_precision.check_loaded(logs)
    adapter.check_loaded(models.ToolCallResult, tools.StructuredToolResult, **options)
    adapter.install(tool_calling_llm.ToolCallingLLM, models.ToolCallResult, **options)


if __name__ == "__main__":
    sys.exit(main())
