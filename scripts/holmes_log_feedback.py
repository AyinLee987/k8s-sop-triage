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
    if with_endpoint or with_cart or with_coach:
        del sys.argv[1]
    if sys.argv[1:2] and sys.argv[1] in (
        "--with-window-ms", "--with-endpoint-feedback", "--with-cart-feedback", "--with-coach-feedback"
    ):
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
    elif with_coach:
        from triage import coach_feedback

        _configure(root, with_ms, adapter=coach_feedback)
    else:
        _configure(root, with_ms)
    return run()


def _configure(root, with_ms, *, adapter=log_feedback):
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
    adapter.check_loaded(models.ToolCallResult, tools.StructuredToolResult)
    adapter.install(tool_calling_llm.ToolCallingLLM, models.ToolCallResult)


if __name__ == "__main__":
    sys.exit(main())
